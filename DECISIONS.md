# Decision Log

Dated, in the order things happened. All of Week 1 was built in one session on 2026-12-04 (IST), so
every entry carries that date. Eval run IDs use UTC, which is why they start with `20261203`.
Numbers are copied from files under `backend/spikes/results/` and `backend/evals/results/`.

---

## 2026-12-04 — Raw loop first: what was tedious

`RawLoopRunner` (`backend/src/domains/agent/raw_loop_runner.py`) is a hand-written loop over the
Anthropic Messages API with no framework. What took effort, in the order it came up:

- **Tool schemas.** The API wants `{name, description, input_schema}`. I generate the schema from each
  tool's Pydantic model and strip the `title` keys by hand (`ToolSpec.input_schema`).
- **Replaying the assistant turn.** The assistant content has to go back unchanged, including thinking
  blocks, and every `tool_use` in a turn must be answered in one user message. Easy to get subtly
  wrong; there are tests for both.
- **A typed way to finish.** There is no built-in "final answer with a type", so `respond` is an
  ordinary tool that the loop treats as terminal, with its own validation and error path.
- **State.** Chat history is rebuilt from the database as plain text on every run. Nothing in the
  loop remembers earlier tool results between turns.
- **Retries and timeouts.** Left to the SDK (`max_retries`, `timeout`). Mapping SDK exceptions to
  `LLM_ERROR` / `LLM_TIMEOUT` is manual.
- **Usage.** Tokens come back per call; cost, per-step latency, and run totals are my own bookkeeping
  (`TraceRecorder`, `UsageLedger`).
- **Streaming.** Not done. The loop waits for each full response.

None of it was hard, but all of it is code I now own and test.

## 2026-12-04 — Model settings deviate from the spec: no temperature, `effort=low`

**Options:** send `LLM_TEMPERATURE=0` as the spec's `.env.example` says; or drop it.
**Decision:** drop `LLM_TEMPERATURE`; add `LLM_EFFORT=low` and `LLM_MAX_TOKENS=4096`.
**Why:** current Anthropic documentation for `claude-haiku-5-5` says non-default sampling parameters
are rejected with a 400, and that thinking is adaptive and controlled by `output_config.effort`. I did
not test sending a temperature; I followed the documentation.
**Trade-off:** runs are not deterministic, which the evals showed (see the flaky cases below). Week 3
should try `effort=medium` as a measured experiment.

## 2026-12-04 — `out_of_scope` outcome added for Week 1

**Options:** build Week 2's query analysis now; leave off-topic messages to the model's own wording;
add an `out_of_scope` outcome and let code supply the refusal.
**Decision:** the third. `respond(outcome="out_of_scope")` makes code return the fixed refusal in
`standard_responses.py`.
**Why:** query analysis is Week 2 scope, but G-010 needs a fixed refusal with zero tool calls. This
keeps "the model proposes, code decides".
**Trade-off:** the outcome list differs from spec section 5.2 until Week 2 moves the scope check in
front of the agent. `confirmation_requested` and `ticket_created` are not in the Week 1 list.

## 2026-12-04 — Week 1 scope: all six read tools, conversations persisted

- **All read tools, not just three.** Section 15 lists `get_order`, `search_policy`,
  `check_return_eligibility`, and `respond` for Week 1, but examples 1 and 5 need
  `get_shipment_status` and `list_customer_orders`. `get_policy` came along with `search_policy`.
  No write tool exists; a test asserts it.
- **Conversations and messages are stored now**, because the Chat tab must restore history. The
  agent gets the last 6 exchanges as plain text. There is no query rewrite.
- **Examples 2 and 4 stop at the decision.** The agent explains eligibility (self-service return, or
  staff review with the proposed amount) and says the support team completes it. It never claims a
  return was started or a refund issued. Tickets and confirmation are Week 2.
- **Instructor is not installed.** The spec uses it for query analysis and the judge, both later weeks.
- **Policy search is FTS5** as the spec says, with the query sanitised into quoted OR terms.

## 2026-12-04 — Framework shortlist

Needs from spec section 13.1: typed tool schemas from Pydantic, access to every step with tokens and
latency, pausing for confirmation, clean use of the Anthropic API, low overhead.

| Candidate | Shortlisted? | Reason |
|---|---|---|
| Pydantic AI | Spiked | Built around Pydantic types, which is how the tools are already defined |
| LangGraph | Spiked | Explicit graph with interrupts and checkpoints, a natural fit for approval flows |
| Claude Agent SDK | Not spiked | It packages the Claude Code harness with built-in file and shell tools. This agent needs seven narrow tools and no filesystem, so most of it would be switched off. This is a judgement from its documentation, not a measurement. |
| No framework | Baseline | Already built: the raw loop |

## 2026-12-04 — Spike results: Pydantic AI vs LangGraph

Both spikes ran the same two probes against `claude-haiku-5-5` using this repo's real `get_order`
tool, executor, prompt, and seed data: (1) the loop with one tool and a typed `respond`, (2) holding
a write tool until approval. Scripts: `backend/spikes/`. Raw output: `backend/spikes/results/`.
Each spike took well under the two-hour limit and both worked on the first run.

| Need | Pydantic AI 2.78.0 | LangGraph 1.2.25 + langchain-anthropic 1.8.0 |
|---|---|---|
| Typed tools from Pydantic | `Tool.from_schema` took our JSON schema and routed the call to our executor | `StructuredTool.from_function(args_schema=...)` took our Pydantic model |
| Typed final answer | Built in: `ToolOutput(RespondInput, name="respond")` validated it and ended the run | Not built in: I wrote the `respond` routing edge and parsed the arguments myself |
| Every step with tokens and latency | `ModelResponse.usage` and `.duration` on each response | Tokens on `usage_metadata`; no latency, so the node times the call itself |
| Pause for confirmation | `requires_approval=True` returned `DeferredToolRequests`; the paused conversation serialised to 1,706 bytes of JSON and resumed from that JSON | `interrupt()` paused and `Command(resume=True)` resumed, with `InMemorySaver`. Surviving a restart needs a persistent saver from a separate package, which I did not install or test |
| Anthropic API | Worked with `anthropic_effort`, no temperature sent | Worked with `output_config={"effort": ...}`, no temperature sent |
| Packages in the spike environment | 57 | 79 |
| Import time, warm | about 13.7–14.2 s | about 13.3–13.6 s |
| Spike script length | 188 lines | 247 lines |

Honest caveats: import times are from one slow laptop and are equal within noise (the first cold
import was 51 s and 42 s). Token counts were identical for the first model call (1,806 in / 50 out).
Wall time for probe 1 was 2,775 ms vs 4,514 ms, a single sample each, which says nothing reliable.
I did not test LangGraph's prebuilt `create_react_agent`; I built the graph by hand.

## 2026-12-04 — Framework decision: Pydantic AI

**Options:** Pydantic AI; LangGraph; keep only the raw loop.
**Decision:** Pydantic AI for `FrameworkRunner`. The raw loop stays in the repo (`AGENT_RUNNER=raw`).
**Why:**
1. The typed terminal tool and per-step usage and duration came built in. With LangGraph I wrote and
   would have to test both myself, which is the same work the raw loop already needed.
2. The approval pause is plain JSON I can store in our own `pending_actions` table in Week 2. The
   LangGraph route adds a checkpointer package with its own tables.
3. 22 fewer packages, and `FunctionModel` gave scripted tests with no API calls.
**Trade-off:** Pydantic AI is moving fast (it is at 2.78) and its surface is large; I pinned
`>=2.78` and use a small part of it. LangGraph's explicit graph would be easier to draw and reason
about if the flow grows many branches. Revisit if Week 2's confirmation flow fights the framework.
**Found while integrating:**
- It runs tool functions concurrently by default. Our handlers share one database session, so every
  tool is registered with `sequential=True`.
- It prints a startup banner; `PYDANTIC_AI_NO_BANNER=1` is set before import to keep CLI output clean.
- `respond` is a framework output tool, so it does not pass through our executor on its own. The
  runner records it through the executor afterwards so both runners produce the same trace.
- The step cap maps to `UsageLimits(request_limit=RUN_MAX_STEPS)`.

## 2026-12-04 — First golden-set results, then four changes

15 cases in `backend/evals/datasets/golden.jsonl`, adapted from spec section 11.3 to Week 1 scope:
G-003, G-004, and G-013 check the eligibility decision instead of a ticket, and G-012 (cancel a
pending action) is replaced by a multi-item clarification case until Week 2.

| Step | What changed | Raw | Framework | Run IDs |
|---|---|---|---|---|
| First run | — | 12/15 | 14/15 | `20261203-191323-golden-raw`, `20261203-191344-golden-framework` |
| A | `respond` outcome descriptions: a decline is still `answered`; `not_found` only when a tool said so | 13/15 | 13/15 | `…191812…`, `…191833…` |
| A, repeated | Nothing. My first attempt at change B failed to apply, so this is an accidental repeat | 13/15 | 13/15 | `…191915…`, `…191936…` |
| B | Prompt: list the customer's orders before asking for an order number | 15/15, 15/15 | 15/15, 15/15 | `…192016…` to `…192128…` |
| B, two cases × 3 | Repeats of G-006 and G-012 only, to check stability | 7 of 12 case-runs passed across both runners | | `…192359…` to `…192458…` |
| C | `respond` takes `message` before `outcome`, and the description says a reply that asks for a detail is `needs_clarification` | 12 of 12 case-runs; full set 14/15 and 15/15 | full set 15/15, 15/15 | `…192601…` to `…192832…` |
| D | Code: a plain-text reply is no longer accepted as `answered`; the runner asks once for the `respond` call | 15/15 × 3 | 15/15 × 3 | `…203412…` to `…203614…` |

What I learned:

- **The two 15/15 runs after change B were partly luck.** Repeating the two clarification cases
  showed 5 failures in 12. A single green run is not evidence.
- **The real cause was in my code, not the prompt.** The API walk-through showed the model sometimes
  writing its question as plain text without calling `respond`, and both runners defaulted that to
  `answered`. Change D fixes the default: the outcome is never guessed. In the framework runner this
  meant removing `str` from the allowed output types so Pydantic AI retries once by itself.
- **`config.json` records the HEAD commit, not uncommitted edits.** Runs made after a change but
  before its commit show the previous commit hash. The table above is the reliable mapping.
- Change D costs an extra model call when the nudge fires (G-006 on the framework used 3 calls
  instead of 2 in `20261203-203614-golden-framework`).

## 2026-12-04 — Week 1 reflection

- The eligibility decision was never wrong in any run: every failure was about which tool to call
  first or how the reply was labelled. Keeping the rules in code paid off immediately.
- Both runners now score the same and cost the same (about $0.001 and 2.6 model calls per case in
  the final runs). The framework did not change quality; it removed code I would otherwise maintain.
- Known gaps going into Week 2: no query analysis, no output validation (a reply could still state a
  wrong date and no check would catch it at run time), no step cost or time cap, no retries beyond
  the SDK's, and the seeded injection in `refunds.md` and order 1050's note is not yet covered by an
  eval case.
- Run-to-run variance is real at `effort=low`. Week 3's three-run rule should apply to every number.
