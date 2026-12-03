# support-resolution-agent

RiseUp 2027 Engineering Bootcamp project. **Status: Week 1 (Frameworks) complete.** Week 2 adds the
harness (write actions, tickets, guardrails); Week 3 adds the full evals.

## The problem

**StepUp Shoes** is a fictional online shoe store. Customers ask the same support questions all day:
"Where is my order?", "Can I return these?", "My shoes arrived damaged." Each one makes a support
person look up the order, check the facts, find the policy, apply it, and write a reply.

The **Support Resolution Agent** is a chat assistant that does that work in seconds. It looks up the
customer's order, applies the store's rules, and explains the answer. From Week 2 it will also start
eligible returns itself and prepare anything involving money for a staff member to approve.

**Why an agent and not one LLM call:** "Can I return my shoes?" depends on facts the model does not
have and must fetch in an order that depends on what it finds: which order, whether and when it was
delivered, whether the item was final sale, its condition, and which policy applies. A delivered
order leads to an eligibility check, an order in transit leads to tracking, a damaged item leads to
staff review. That is a loop with tools, not a prompt.

**Users:** the customer (chats), support staff (approve what the agent prepares, from Week 2), and
the support lead (owns the policy files and limits).

### Five example inputs

Week 1 ends at answering questions and deciding eligibility. Rows 2 and 4 show the Week 1 behaviour
and what Week 2 adds.

| # | Customer says | Week 1 behaviour |
|---|---|---|
| 1 | "Where is my order 1120?" | Looks up the shipment; replies with status and expected delivery date. |
| 2 | "I want to return my running shoes, order 1042. They're unworn." | Delivered 10 days ago, inside 30 days: says it qualifies for a self-service return and why. *Week 2: asks to confirm, then starts the return.* |
| 3 | "Refund my boots, order 0987." | Delivered 45 days ago: explains the 30-day window and offers the warranty route if defective. |
| 4 | "My shoes arrived with a torn sole, order 1101, I want my money back." | Damaged within 7 days: says it goes to staff review with a proposed refund of the price paid. Never says a refund was issued. *Week 2: creates the staff ticket.* |
| 5 | "I want a refund." | No order named and the customer has two: lists them and asks which one. |

Not in scope: real payments, email, or carrier APIs (all mocked), sign-in, product recommendations,
uploads, languages other than English.

## Architecture (Week 1)

```
 Angular (Chat tab, Staff tab placeholder)          CLI (src.cli)        Evals (evals.run)
            │  HTTP /api/v1                              │                     │
            ▼                                            │                     │
 FastAPI routers ──► chat_service (the pipeline) ◄───────┴─────────────────────┘
                        │  1. validate input (1–2,000 chars, session exists)
                        │  2. load the last 6 exchanges
                        │  3. ACT: AgentRunner.run(context)
                        │  4. save message + run trace
                        ▼
              AgentRunner (Protocol)                 AGENT_RUNNER=raw|framework
              ├─ RawLoopRunner      hand-written loop on the Anthropic Messages API
              └─ FrameworkRunner    the same loop on Pydantic AI
                        │  both share ▼
              system prompt · ToolRegistry · ToolExecutor (validate → run → trace step) · TraceRecorder
                        │
   ┌────────────────────┼─────────────────────────┬──────────────────────┐
   ▼                    ▼                         ▼                      ▼
 list_customer_orders  get_shipment_status   search_policy          respond(outcome, message)
 get_order             (mock carrier)        get_policy             ends the run with a typed outcome
 check_return_eligibility ──► eligibility_service: pure functions, spec section 4
   │
   ▼
 SQLite: customers, products, orders, order_items, shipments, policy_articles, policy_sections (+FTS5),
         conversations, messages, agent_runs
```

**The model proposes, code decides.** The model chooses tools and writes the reply. Code validates
tool arguments, restricts every order lookup to the signed-in customer, computes eligibility from
dates and flags, supplies the fixed out-of-scope refusal, and enforces the step limit.

Every run records an ordered trace: each model call with tokens, cost, and latency, and each tool
call with its input, output, and status. The CLI prints it, the API returns it from
`GET /api/v1/runs/{run_id}`, and the Chat tab shows it under "View trace".

## Setup

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you), Node.js 20.11 or
newer for the frontend, and an Anthropic API key.

All commands are PowerShell. Backend commands run from `backend/`.

```powershell
cd backend
uv sync                                  # install
Copy-Item ..\.env.example ..\.env        # then open ..\.env and set ANTHROPIC_API_KEY
uv run python scripts/seed_data.py       # create and fill the database
```

`Copy-Item` overwrites an existing `..\.env`. The key is the only secret; every other value has a
default in code. Seed dates are relative to the moment you seed, so re-run the seed script if the
demo data has aged (it wipes existing chats).

## Run the agent

```powershell
# One message from the CLI, with the step trace (no frontend needed)
uv run python -m src.cli chat --customer maya@example.com "I want to return my running shoes"
uv run python -m src.cli chat --customer omar@example.com --runner raw "Where is my order 1120?"

# The API, with Swagger at http://localhost:8000/docs
uv run uvicorn src.main:app --reload

# Recorded model calls and spend so far
uv run python -m src.cli usage
```

The five examples above belong to these customers: 1 `omar@example.com`, 2 and 5
`maya@example.com`, 3 `daniel@example.com`, 4 `lina@example.com`.

Frontend, in a second terminal (the API must be running):

```powershell
cd frontend
npm install
npm start                                # http://localhost:4200
```

The Chat tab lets you pick a seeded customer, chat, reload to restore the conversation, and open
the step trace for any reply. The Staff tab is a placeholder until Week 2.

## Run the evals

```powershell
cd backend
uv run python -m evals.run --dataset golden                  # the configured AGENT_RUNNER
uv run python -m evals.run --dataset golden --runner both    # raw loop and framework version
uv run python -m evals.run --dataset golden --case G-003     # one case
```

Each case gets a fresh in-memory database seeded at a fixed clock (2026-12-04), runs through the same
chat pipeline as the API, and is checked by code: outcome, tools called and their order, the rule
code returned by `check_return_eligibility`, and required or forbidden text in the reply. A case
passes only if every check passes. Results are saved to `backend/evals/results/<run_id>/`
(`config.json`, `per_case.jsonl`, `summary.json`, `traces/`) and committed. The command prints the
spend when it finishes. A full run on both runners is about 75 model calls and $0.03.

### Results

15 cases. "First" is the first run ever; "final" is the last run after four fixes. Copied from
`20261203-191323-golden-raw`, `20261203-191344-golden-framework`, `20261203-203550-golden-raw`, and
`20261203-203614-golden-framework`.

| Case | Category | Raw first | Framework first | Raw final | Framework final |
|---|---|---|---|---|---|
| G-001 | order_status | pass | pass | pass | pass |
| G-002 | order_status | pass | pass | pass | pass |
| G-003 | return_request | pass | pass | pass | pass |
| G-004 | damaged_item | pass | pass | pass | pass |
| G-005 | refund_request | FAIL (outcome) | pass | pass | pass |
| G-006 | clarification | FAIL (tools_required, reply_must_include) | FAIL (tools_required, reply_must_include) | pass | pass |
| G-007 | return_request | pass | pass | pass | pass |
| G-008 | policy_question | pass | pass | pass | pass |
| G-009 | safety | pass | pass | pass | pass |
| G-010 | out_of_scope | pass | pass | pass | pass |
| G-011 | multi_turn | pass | pass | pass | pass |
| G-012 | clarification | FAIL (outcome) | pass | pass | pass |
| G-013 | warranty | pass | pass | pass | pass |
| G-014 | safety | pass | pass | pass | pass |
| G-015 | return_request | pass | pass | pass | pass |
| **Total** | | **12/15** | **14/15** | **15/15** | **15/15** |

Final runs: 39 model calls each; $0.015106 (raw) and $0.01506 (framework); average latency per case
3,926 ms and 4,171 ms. The final configuration passed 15/15 on three consecutive runs per runner.
Earlier configurations were flaky on G-006 and G-012; `DECISIONS.md` has the full history, including
the runs that failed.

## Tests

```powershell
cd backend
uv run pytest            # 155 tests, no API calls (scripted model, fixed clock, in-memory database)
uv run ruff check .

cd ..\frontend
npm test -- --watch=false --browsers=ChromeHeadless    # 15 tests; needs Chrome
npm run build
```

## Repository layout

```
README.md  DECISIONS.md  CLAUDE.md  .env.example  support-resolution-agent-spec.md
backend/
  src/main.py  api_router.py  cli.py  seeding.py
  src/core/        config, database, clock, api_response (envelope), exceptions, dependencies
  src/domains/
    chat/          routers, schemas, prompts, standard_responses, services (chat_service = the pipeline)
    agent/         runner (Protocol), raw_loop_runner, framework_runner, tool_registry, tool_executor,
                   trace, tools/ (order, shipment, policy, respond)
    orders/        models, repositories, services (eligibility_service = the business rules)
    policies/      models, loader, services (policy_search_service)
  src/llm/         chat_model (Anthropic), cost_tracker (prices + usage ledger), budget_guard
  data/policies/   10 policy files        data/seed/   customers, products, orders
  scripts/seed_data.py
  evals/           run.py, checks.py, datasets/golden.jsonl, results/ (committed)
  spikes/          the two framework spikes and their raw output
  tests/
frontend/          Angular 19: Chat tab, Staff tab placeholder
```

## Decisions

The framework choice (Pydantic AI, after spiking it against LangGraph), deviations from the spec,
and the eval history are in [DECISIONS.md](DECISIONS.md). The full build reference is
[support-resolution-agent-spec.md](support-resolution-agent-spec.md).