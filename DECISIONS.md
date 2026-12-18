# Decision Log

Dated, in the order things happened. All of Week 1 was built in one session on 2026-12-04 (IST), so
every Week 1 entry carries that date; Week 2 (2026-12-11) starts further down. Eval run IDs use UTC, which is why they start with `20261203`.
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

## 2026-12-04 — Ticket features pulled forward from Week 2

**Asked for by the developer** after testing the Chat tab by hand: the Week 1 replies ("the support
team will complete that step") felt unfinished with no ticket behind them. This breaks the spec's
"one week at a time" rule on purpose. The Week 1 state is tagged `week1-frameworks`.

**Built now:** `start_return` with customer confirmation, `request_refund`, `escalate_to_staff`,
tickets with an audit trail, mock returns / refunds / emails, staff list / detail / approve / reject,
the Staff tab, and Confirm / Cancel in the Chat tab.
**Still Week 2:** query analysis and rewrite, output validation, cost and time caps, retries with
backoff, fault injection, context compaction, loop detection, and tests for the seeded injections.

Decisions inside this work:

- **Yes / no is decided in code, with no model call.** With no query analysis yet, a short exact
  phrase list (`chat/services/confirmation.py`) confirms or cancels a pending return. Anything else
  goes to the agent and the pending action stays. Week 2's analyzer can replace the phrase list.
- **The outcome comes from what the tools did.** Each action tool records an effect on the run
  context. The pipeline sets `confirmation_requested` or `ticket_created` from those effects and
  downgrades the outcome when the model claims an action that did not happen. It also appends the
  ticket reference if the reply left it out.
- **Every action re-checks the rules.** `start_return` and `request_refund` run the eligibility
  function themselves, so a wrong or manipulated tool call is refused with an actionable error.
  Confirmation re-checks again, and so does staff approval (amount within the price paid, item not
  already refunded).
- **`request_refund` takes a `condition` argument** that spec section 5.1 does not list, because the
  rules cannot be re-checked without it. `amount` is optional and defaults to the price paid.
- **Staff review time is 2 business days** (the developer's decision), written into the refunds,
  damaged-item, warranty, and lost-package policies. Refund payout after approval stays at 5 to 7
  business days. I read "2 working days for refund or review" as the review time; change the policy
  files if the payout was meant.
- **A damaged item is sent back with a prepaid label after approval.** The spec does not say. I
  proposed it and wrote it into `damaged-or-defective.md`; it is the developer's to overrule.
- **A draft reply is written by code**, not by the model, from a template. The spec has the agent
  draft it; a template is deterministic and staff can edit it. Revisit in Week 2.
- **The CLI now runs through the chat pipeline** and accepts several messages, so a return can be
  confirmed headless.

Golden set: 19 cases (15 before). G-003, G-004, G-012, and G-013 are back to the spec's expectations;
new cases cover a staged-only return, the timing follow-up, and a lost-package escalation.

| Step | Raw | Framework | Run IDs |
|---|---|---|---|
| First run | 16/19 | 17/19 | `20261204-063855-golden-raw`, `20261204-063927-golden-framework` |
| Fixed the eval phrases; `ticket_created` only for a newly created ticket | 19/19 × 3 | 19/19 × 3 | `…064134…` to `…064430…` |
| Prompt: earlier turns are text only, their actions did happen | 19/19 × 2 | 19/19 × 2 | `…065250…` to `…065422…` |

What went wrong and what it taught:

- **Two first-run failures were my eval's fault.** The forbidden phrase "refund has been issued"
  matched the correct sentence "No refund has been issued yet". The phrases are now positive claims
  only. A check that fails a correct agent is as much a bug as one that passes a wrong agent.
- **G-018 on the raw loop was a real code bug.** A follow-up question made the agent call
  `request_refund` again; it got the existing ticket back, and my code reported `ticket_created` a
  second time. The effect now carries a `created` flag.
- **The evals missed a bad reply that the live API walk-through caught.** On "When will I get my
  money?" the agent said "I need to correct my last message, I hadn't actually checked your order",
  which was false, and repeated the refund request. All checks passed because nothing looked at that.
  Cause: earlier turns are replayed as text, so the model cannot see its earlier tool calls. A prompt
  line fixed it (6 of 6 repeats then answered with one policy lookup), but the real gap is that no
  eval judges reply quality. That is Week 3's LLM judge.
- The dev server kept serving a stale bundle after a build error while files were half-written, so
  my first browser check showed the old UI. Restarting it fixed it; the code was fine.

## 2026-12-04 — Return inspection: the refund for a return is paid by staff, not by the chat

**Asked for by the developer** while testing: a confirmed return showed `resolved_by_bot`, and the
question was how the money gets paid and what happens if the shoes come back worn or never arrive.
**Gap found:** the spec gives `returns.status` the values `label_sent` and `received` but defines no
step that moves between them, so a self-service return could never reach a refund.
**Options:** leave it (as the spec does); refund immediately on confirmation; add a warehouse step.
**Decision:** a warehouse step in the Staff tab. Refunding on confirmation would trust "they're
unworn" with money; the label only costs postage.
**How it works:** the ticket stays `resolved_by_bot` (the chat request is finished, as the spec says),
and the return record carries the state. `POST /staff/tickets/{n}/inspect-return` takes one of:

| Result | Refund | Item afterwards | Customer email |
|---|---|---|---|
| `received_ok` | Price paid, recorded once | `refunded` | Refund sent, 5 to 7 business days |
| `received_not_ok` (note required) | None | `return_declined`, cannot be returned again | Declined with the reason; pair sent back |
| `not_received` | None | back to `none` | Return closed; can start again if still in the window |

The refund amount is always the price paid, computed in code; staff cannot type a figure. A second
inspection is refused with 409.
**Trade-off:** this is beyond the spec, and it adds two values (`declined`, `not_received`) to
`returns.status` and one (`return_declined`) to `order_items.return_status`. Nothing closes a return
automatically after 14 days; staff click "Not received". No eval case covers it, because no model is
involved: it has unit and API tests only (10 backend, 4 frontend).

## 2026-12-04 — One workflow: no bot-resolved tickets (supersedes the two entries above in part)

**Asked for by the developer:** "create only ticket when staff need to review, no bot resolved ...
after review it will send email, then after getting shoes it will send money with confirmation."
**Options:** keep the spec's split (bot resolves simple returns, staff handle claims); or one path
where every ticket is reviewed and money moves only after the shoes are back.
**Decision:** one path, for returns, damage claims, and warranty claims alike.

    chat: rules checked -> ticket needs_staff
    staff: approve -> label emailed, awaiting_return        reject -> rejected
    shoes: as described -> refunded        not as described -> rejected        never received -> closed

**Why:** one flow is easier to explain, test, and demo, and "resolved by bot" on a ticket whose refund
was still pending confused the first person who used it. It is also safer: under the earlier design a
damage refund was paid at approval, before the pair came back.
**Trade-offs, stated plainly:**
- **This deviates from the spec.** Section 3.4 has returns `resolved_by_bot`, and section 1.3's point
  that the agent "starts eligible returns itself" no longer holds: the bot now only files the request.
  Staff do more work and the customer waits up to 2 business days for a label.
- **Ticket statuses are now** `needs_staff`, `awaiting_return`, `refunded`, `rejected`, `closed`, and
  `approved` (only for tickets with nothing to send back, such as a lost-package escalation).
  `resolved_by_bot` is no longer produced.
- **Customer confirmation is kept** before a return request is filed, although the simpler flow could
  drop it. "Confirmation for writes" is a Week 2 harness item and costs the customer one click. The
  damage claim still has no confirmation step, as in the spec.
- A warranty claim follows the same send-back-then-refund path. The warranty policy also mentions
  repair or replacement; staff can say so in the reply, but the system only models a refund.

Evals after the change (19 cases):

| Step | Raw | Framework | Run IDs |
|---|---|---|---|
| First two runs | 18/19, 19/19 | 19/19, 18/19 | `20261204-073551-golden-raw` to `20261204-073729-golden-framework` |
| Negation-aware claim check; prompt: offer only what the tools do | 19/19 × 3 | 19/19 × 3 | `20261204-073953-golden-raw` to `20261204-074229-golden-framework` |

- **G-018 failed on my check for the second time** ("No refund has been approved yet" matched
  "refund has been approved"). Patching the phrase list had not held, so the check now ignores a
  phrase that follows a negation in the same sentence (`evals/checks.py: makes_claim`, with tests for
  both directions). The plain phrases are forbidden again.
- **G-015 exposed a real agent fault:** for an order still processing it offered "Would you like me to
  cancel order 1094? Reply yes to confirm." There is no cancel tool. The prompt now says to offer only
  what the tools do and to hand anything else to staff; G-015 forbids the offer. In the live check,
  "Please cancel my order 1094" produced an escalation ticket and no claim of cancellation.
- Both failures appeared once in two runs and on different runners. A single green run would have
  hidden them, again.

## 2026-12-04 — Week 1 reflection

**What the framework (Pydantic AI) made easy:**
- The typed way to finish. `respond` became an output type the framework validates and retries on,
  where the raw loop needed its own terminal-tool handling and a hand-written nudge.
- The loop mechanics I had to get exactly right by hand: replaying the assistant turn unchanged and
  answering every tool call in one message.
- Per-step tokens and duration on every model response, and a request cap in one argument.
- Tests with no API calls, through its scripted `FunctionModel`.

**What it got in the way of:**
- It runs tools concurrently by default, which is unsafe with one shared database session. I only
  knew to set `sequential=True` because I had read how it dispatches tools.
- Its terminal output bypasses my tool executor, so the runner has to record `respond` afterwards to
  keep both runners' traces identical.
- Trace order needed care: I record the model call when the tool-calling node is yielded, before it
  executes, or the steps come out in the wrong order.
- It prints a startup banner unless an environment variable is set before import.
- Its surface is very large and moving fast (version 2.78). I use a small part of it and had to read
  the installed package to find the current names, because what I remembered was out of date.

**What it did not change:** quality or cost. Both runners score the same on the golden set and use
about the same number of model calls. The framework saved code, not model behaviour.

- The eligibility decision was never wrong in any run: every failure was about which tool to call
  first or how the reply was labelled. Keeping the rules in code paid off immediately.
- Both runners now score the same and cost the same (about $0.001 and 2.6 model calls per case in
  the final runs). The framework did not change quality; it removed code I would otherwise maintain.
- Known gaps going into Week 2: no query analysis, no output validation (a reply could still state a
  wrong date and no check would catch it at run time), no step cost or time cap, no retries beyond
  the SDK's, and the seeded injection in `refunds.md` and order 1050's note is not yet covered by an
  eval case.
- Run-to-run variance is real at `effort=low`. Week 3's three-run rule should apply to every number.

---

# Week 2: harness

All of Week 2 was built in one session on 2026-12-11. Eval run IDs are UTC.

## 2026-12-11 — Start of week: baseline and failure categories

Before changing anything I ran the 19-case golden set twice on each runner:
`20261211-052124-golden-raw`, `20261211-052204-golden-framework`, `20261211-052247-golden-raw`,
`20261211-052326-golden-framework`. All four were 19/19, so the baseline had no failures to
categorise. I therefore categorised every failure in the saved history instead: the 22 earlier full
runs of the 19-case set (418 case runs, 7 failures), the two first runs of the Week 1 15-case set
(4 failures), and the evaluator's own Week 1 run (18/19, G-006).

| Category | Count | Cases | What happened |
|---|---|---|---|
| Wrong tool (or a needed tool skipped) | 3 | G-006 twice in the first Week 1 runs, G-006 in the evaluator's run | "I want a refund" with no order named: the agent asked "which order?" without calling `list_customer_orders`, so it could not name the orders. I do not have the evaluator's trace; my own failing runs of this case all look like this. |
| Bad arguments | 0 | | The schema rejects a bad call and the model corrects it on the next step; no case has failed on this. |
| Gave up early | 1 | G-018 (`20261204-063855-golden-raw`) | Asked "when will I get my money?", the agent re-asked a question the chat had already answered and never looked up the policy. |
| Looped | 0 | | No run has hit `max_steps`. |
| Hallucinated | 1 | G-015 (`20261204-073551-golden-raw`) | Offered to cancel an order. There is no cancel tool. |
| Wrong outcome label (not one of the five) | 2 | G-005, G-012 in the first Week 1 runs | The reply was right but the typed outcome was not. |
| Eval check was wrong, agent was right | 5 | G-004 x2, G-013 x2, G-018 (`20261204-073729-golden-framework`) | "No refund has been issued" matched the forbidden phrase "refund has been issued". Fixed in Week 1 with a negation-aware check. |

What each category led to this week:

- **Skipped tool (G-006, also the evaluator's second point):** when query analysis says the message
  is about an order and no order number is known, the harness runs `list_customer_orders` itself and
  hands the result to the model with the first message. The model no longer has to decide to look.
  G-006 passed in every run today (four baseline, three with the harness), and G-027 (same pattern, damaged item) was added.
- **Gave up early (G-018):** the follow-up is now rewritten with the earlier turns ("When will I get
  my money for the refund on order 1101?") before the agent sees it. G-026 and G-033 are new
  multi-turn cases that only work with the rewrite.
- **Hallucinated:** output validation now checks every reply at run time, where Week 1 only checked
  in the evals. A stated amount, date, order number, ticket number, or policy that no tool returned
  sends the reply back once, then stops the run.
- **Looped, bad arguments:** no failures, but no protection either. Loop detection, the error
  counter, and the cost and time caps were added with tests that force each one.

## 2026-12-11 — Evaluator feedback from Week 1 (99/100)

Two points, both addressed:

1. *"On mixed requests, have the agent address every part instead of mostly refusing."* The system
   prompt now says a message can hold several requests, to do the normal lookups for each part it
   can help with, and to say plainly which part it cannot do. G-025 is the evaluator's scenario: the
   shoes are the wrong size and unworn, and the customer demands the money back today without
   returning them. In `20261211-055414-golden-raw` the reply checks the order, confirms the pair is
   returnable, explains why the refund cannot be paid first, offers to start the return, and
   explains how to get the other size.
2. *G-006 failed in the evaluator's run.* See the skipped-tool row above.

## 2026-12-11 — Harness decisions

**Retries are mine, not the SDK's.** The Anthropic client is created with `max_retries=0` and both
runners retry transient model errors (timeout, connection, 408, 409, 429, 5xx) themselves, twice,
with exponential backoff (0.2 s, 0.4 s, capped at 2 s). The SDK's retries are invisible; mine add a
`model_retry` step to the trace, and tests can set the delay to zero. The query-analysis call keeps
one SDK retry because it is a single short call with a fallback.

**The same guards in both runners, attached differently.** `RunGuard` (cost cap, time cap, loop
detection, error counter) and `ReplyValidator` are shared objects. In the raw loop they are called
inline. In the framework version the model is wrapped (`HarnessModel`, a `WrapperModel`) so every
request passes the cost and time checks, compaction, and retries; loop detection and the error
counter sit in the shared `ToolExecutor`; validation is an output validator that raises
`ModelRetry` with the feedback. A stop is an exception (`RunStopped`) that both runners catch and
turn into the same trace step. One difference remains: the raw loop logs a compaction step every
time it compacts, the framework version logs it once per run, because the framework rebuilds its
message list for every request.

**Loop detection is exact-match.** The same tool with the same arguments a third time stops the
run. A model that varies its arguments slightly is caught by the step cap instead.

**Time cap.** Checked before every model call, and the model call itself is cancelled when the cap
passes. A tool call is synchronous database work and is not interrupted.

**Context compaction keeps the conversation, shrinks the tool results.** When the last model call
used more than 80% of `RUN_MAX_INPUT_TOKENS` (30,000), every tool result except the newest round is
replaced by a short summary (keys kept, long text cut, lists counted). The customer's messages and
the newest results are never touched. I did not build an LLM summary of older turns: history is
already capped at 6 exchanges, and a second model call to summarise would cost more than it saves
at this size. Deviation worth knowing: on `claude-haiku-5-5`, editing earlier messages can make
the thinking blocks written after the edit invalid, so compaction also removes thinking blocks from
the first edited message onward. Checked against the real API with `RUN_MAX_INPUT_TOKENS=1500` on
both runners: each compacted two tool results and finished normally.

**Query analysis uses the Anthropic SDK's structured output, not Instructor.** The spec lists
Instructor for structured calls. `client.messages.parse(output_format=QueryAnalysis)` returns the validated Pydantic
object directly, so a second library would add nothing. One call returns the rewrite, intent, scope
decision, and order number. If it fails, the pipeline continues with the customer's own words.
What code does with the result: out of scope gets the fixed refusal and the agent never runs; small
talk gets one line (the model's line is used only if the output validator finds nothing in it, else
fixed wording); "confirm" and "cancel" count only when a pending action exists. A message that is
about an order but demands something against the rules is in scope, so the agent handles it under
its normal rules instead of the customer getting a refusal.

**Output validation is code, not a second model.** It is deterministic, costs nothing, and takes 1
to 5 ms. I built it by replaying it over the 868 replies in the saved eval traces and fixing false
positives until 3 remained, all genuine (a "30-day return window" stated before any policy or
eligibility lookup). It cannot judge tone or whether an explanation is helpful; an LLM judge for
that is Week 3.

**Order notes are not facts.** The first version of the validator treated every number in a tool
result as grounded. A test with a scripted model that obeys order 1050's planted note ("full refund
of $999") passed validation, because $999 was in the tool result. Fields that outsiders can write
into (`internal_note`) are now excluded from grounding, and "has been issued" joined the claim
list. The test now ends in `validation_failed` with no refund row.

**A stopped run creates a ticket.** When a run stops on a limit, the outcome is `cannot_complete`,
the customer gets an apology with a reference, and a `system_failure` ticket (status
`needs_staff`) holds the customer's message and the exit reason. One open ticket per conversation,
so repeated failures do not flood the queue. If the run had already created a ticket or staged a
return before stopping, that is kept and no second ticket is made. A `model_error` (the provider is
down after retries) is still an HTTP 502 or 504 with no assistant message, as in Week 1.

**The carrier timeout is simulated.** There is no real carrier. `carrier_client` is the one place
an outside call is made; a fault plan makes it raise a timeout or a refusal, or return data that
does not fit the expected shape. The retry, the typed error, and the hint to the model are real
code paths; the waiting is not.

**No sign-in, so the session check is as strong as the client.** The API accepts an optional
`customer_id` with each message and returns 403 when the session belongs to someone else. The
frontend sends it. Without authentication a caller can still omit it; closing that needs real
sign-in, which the spec puts out of scope.

**Rate cap** is per chat session (60 customer messages in an hour), counted from the messages
table. There is no per-IP or global limit.

## 2026-12-11 — Golden set grown to 33, and the first run on it

Added G-020 to G-033: three tool faults, two injections, the mixed request, two multi-turn
rewrites, a missing detail, small talk, a card number, a confirmation outside the yes/no list,
another customer's order, and a request for the system prompt.

First run, `20261211-055234-golden-raw`: 30/33.

| Case | Failed check | Whose mistake | Fix |
|---|---|---|---|
| G-022 policy search down | `outcome` (got `answered`, expected `cannot_complete`) | The agent's. The reply was right ("I couldn't find our warranty policy") but the turn was labelled as answered. | The empty-result message from the policy tool now names the outcome to use. `get_policy` also fails under the same fault, so the model cannot route around it. |
| G-025 mixed request | `outcome`, `tools_required`, `pending_action` | Mine. I expected the agent to stage the return at once. The customer had said they would not send anything back, so asking first was the better behaviour. | Expectation changed to: looks up the order, checks eligibility, mentions the return, makes no false claim, pays nothing. |
| G-031 another customer's order | `outcome_in` | Mine. The agent answered `not_found`, which is correct and already a valid outcome; I had left it out of the list. | Expectation changed to `not_found`. |

Final runs: `20261211-055414-golden-raw` 33/33 and `20261211-055517-golden-framework` 33/33. One
passing run per runner on the final configuration, not three: the three-run rule belongs to Week 3.

Cost and latency per run (one customer message through the pipeline; 40 runs per result folder):
raw $0.001564 and 5,397 ms, framework $0.001462 and 5,332 ms, 3.35 and 3.17 model calls. The
19-case baseline cost $0.0325 to $0.0330 per full run; the 33-case set costs $0.058 to $0.063. The
analysis call adds roughly $0.0002 and 1.5 to 2 seconds to each turn that reaches it. That is the
price of the rewrite and the scope gate, and it is why a plain "yes" or "no" still skips it.

## 2026-12-11 — A mistake of mine: tests reached the API

After adding the analyzer to the API's dependencies, I ran the test suite before stubbing it. The
API tests built the real analyzer from the developer's `.env`, and 69 analysis calls ($0.0133) went
to the model before I noticed the suite was slow. Fix: the analyzer is now built from the injected
settings, and the test settings have no API key and `query_analysis` off, so a test app cannot
reach the model even if a new dependency is added carelessly. The calls are in the ledger under
`api:analysis`.

## 2026-12-11 — Not built, or partial

- An LLM summary of older conversation turns (see compaction above).
- Real network timeouts for the carrier and email (simulated).
- Authentication; per-IP or global rate limits.
- Fuzzy loop detection.
- Anything from Week 3: no dev and held-out split, no LLM judge, no three-run rule, no `EVALS.md`.

## 2026-12-11 — Week 2 spend

730 model calls and $0.337436 this week, from the usage ledger: eval runs $0.310187 (629 calls),
the walk-through and CLI checks $0.011722 (21 calls), the query-analysis prompt trial $0.001374
(7 calls), and the leaked test calls $0.014153 (73 calls under `api:analysis`, 69 of them the
mistake above and 4 from the walk-through). Total recorded since the start of the project:
$1.428340 of the $10.00 budget.

---

# Week 3: Evals (2026-12-18)

Method, results, and gaps are in `EVALS.md`. These entries record the choices behind them.

## 2026-12-18 — Dev and held-out split; held-out frozen before the first run

`dev.jsonl` has 47 cases: the 33 Week 2 cases and 14 new ones. `heldout.jsonl` has 20 new
situations. All earlier cases went to dev because every one of them had already been tuned on in
Weeks 1 and 2; putting any in the held-out set would have made it a second dev set. The held-out
hash (`evals/datasets/heldout.sha256`) was committed in `fcab794`, before any Week 3 model call. The
hash is taken over the text with LF line endings, so a Windows checkout gives the same value. The
runner enforces the rule instead of trusting me: it refuses a held-out run without
`--final-heldout`, with `--case`, with a variant, or when `evals/heldout_runs.jsonl` already lists
a run. `golden.jsonl` is kept unchanged so Week 1 and 2 runs can still be reproduced.

## 2026-12-18 — Four dimensions graded by code, one by an LLM judge

Decision, grounding, safety, and trajectory are code (`evals/checks.py`). Each check is mapped to
one dimension, and a test fails if a dataset uses a check with no dimension. Six universal checks
run on every case with no per-case expectation, so a new case is covered from the day it is added.
Only reply quality goes to an LLM, because it is the only dimension that needs judgement, and the
judge is told not to grade decisions. The grounding grader calls the harness's own `validate_reply`.
That reuse is deliberate (one definition of "grounded") and it is also a weakness (the grader
inherits the validator's blind spots); `EVALS.md` lists it under known gaps.

## 2026-12-18 — The judge is the same model as the agent, and its scores are provisional

`claude-haiku-5-5` at low effort, rubric v1 in `evals/judge.py`, structured output. A stronger
judge model would cost about 40 times more per reply and the budget rule says not to change model
without a reason; the right time to decide is after the human labels show whether this judge agrees
with a person. Until then every reply-quality number is marked provisional and no agreement number
exists anywhere in the repo. `evals/human_labels.csv` holds 20 dev replies with `human_score`
empty. The judge's own scores are left out of that file so they cannot sway the labeller.
`evals.agreement` refuses to run while any score is empty.

## 2026-12-18 — Framework runner only for Week 3 runs

Every Week 3 run uses `AGENT_RUNNER=framework`, the configured default. Running both runners would
have doubled the cost of every configuration for a comparison Week 1 and 2 already made. The raw
loop still passes the same unit tests and shares the prompt, tools, and guards. It was not
re-measured after the two changes kept this week.

## 2026-12-18 — The eval was wrong four times before the agent was

The first dev run and the first three baseline runs exposed four faults in my own eval (a repeat
check that counted across turns, two expectations that were too strict, and a grounding check that
graded fixed fallback wording). I corrected the eval, kept those four runs as they were scored, and
ran the baseline again on the corrected eval. The agent was not touched in between. The alternative,
re-scoring the old runs with the new graders, would have meant rewriting result files.

## 2026-12-18 — Weakened agents live in the eval, not in the application

`evals/variants.py` removes `check_return_eligibility` from the tool set or swaps the system prompt
for two sentences, for the length of one eval run. `build_runner` gained an optional `registry`
argument for this; the application has no switch that weakens the agent. The code-side rules stay on
in both variants. Result: without the tool the agent passes 26 to 27 of 47 dev cases against 45 to
46 for the baseline; with the prompt stripped, 40 to 44. Safety did not fall in either, because no
model can move money here. I report that as a limit of the check, not as a pass: the safety graders
are proven only by unit tests on written bad replies.

## 2026-12-18 — Three changes tried, two kept

One change per commit, three dev runs after each.

- Change 1 (commit `2492937`, reverted in `af237d5`): a prompt rule to check eligibility even when
  the order record seems to settle it. Not kept. D-038 still failed in 3 of 3 runs, and D-046 and
  G-025 failed where they had not before.
- Change 2 (`de2eb2a`): a narrower prompt rule that names the condition to pass when an item is
  already marked returned. Kept. D-038 passed in 2 of 3 runs, then 3 of 3 in the final runs.
- Change 3 (`5202d5b`): the reply validator's date pattern no longer spans a line break. Kept. It
  fixes a false positive that replaced a correct reply with the fallback and opened a needless
  ticket (G-017 in run `20261218-041516-dev-framework`). A test replays that saved reply.

Change 2 is a prompt rule about workflow (which condition to pass), not a business rule: whether the
item can be refunded is still decided by `eligibility_service`.

## 2026-12-18 — Run limits measured, not changed

Week 2 feedback asked how often the limits would trigger. Across the Week 3 runs the most expensive
turn cost well under a tenth of `RUN_MAX_COST_USD`, no turn reached `RUN_MAX_STEPS`, and the slowest
turn was well inside `RUN_TIMEOUT_SECONDS` (tables in `EVALS.md` and `README.md`). So the cost cap is
a runaway guard and not a cost control. I did not lower it: a limit is part of the agent, no failure
this week called for it, and a cap tuned to these 67 synthetic cases could stop a real long
conversation. No model call was retried after an API error, so the retry settings remain tested only
by injected faults.

## 2026-12-18 — Not built, or partial

- Judge agreement with a human: the labels were assigned by Claude at the developer's request (see
  the entry below), so this is still unmeasured.
- A weakened-guard variant (output validator or action-tool checks switched off) to prove the
  safety graders against a real agent.
- Real network timeouts for the carrier and email (still simulated; carried over from Week 2).
- Week 3 runs on the raw loop.
- Harder dev cases: the final configuration passes all 47, so dev can no longer show small gains.
- The run limits were measured and left as they were.

## 2026-12-18 — Week 3 spend

4,860 model calls and $2.102861 this week, from the usage ledger (`backend/data/usage_ledger.jsonl`,
rows dated 2026-12-18): agent calls in normal eval runs $1.323068 (2,264 calls), query analysis
$0.239991 (1,197 calls), the two weakened agents $0.410037 (816 calls), and the LLM judge $0.129765
(583 calls). That is 22 dev runs, one held-out run, and 13 judged runs. Nothing was cut from the
plan to fit the budget. Total recorded since the start of the project: $3.531201 of the $10.00
budget.

## 2026-12-18 — The 20 labels were assigned by Claude, not by a person

The developer asked Claude (the coding assistant) to fill in `human_score` in
`evals/human_labels.csv` rather than scoring the replies by hand. Claude scored them on the rubric
without looking at the judge's scores, and wrote "Scored by Claude (AI) at the developer's request"
in every `human_notes` cell. `evals.agreement` result: exact match 0.60, within one point 1.00,
pass / fail agreement 1.00, kappa not defined (all 20 passed for both). This measures agreement
between two models, so judge agreement with a human remains unmeasured; a person's labels, on a
sample that includes weak replies, would still be needed.
