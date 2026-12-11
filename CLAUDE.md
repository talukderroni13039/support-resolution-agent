# Notes for coding agents

Build reference: `support-resolution-agent-spec.md`. Follow its section 17 build rules. Week 1
(tag `week1-frameworks`) and Week 2 (the harness, 2026-12-11) are done; see `DECISIONS.md` for what
is and is not built. Week 3 (dev and held-out eval split, LLM judge, `EVALS.md`) is not started.
Build one bootcamp week at a time and do not start a later week's scope early.

## Commands (PowerShell, from `backend/`)

```powershell
uv sync
uv run pytest                                              # no API calls
uv run ruff check . ; uv run ruff format .
uv run python scripts/seed_data.py                         # wipes and reseeds data/app.db
uv run python -m src.cli chat --customer maya@example.com "..."
uv run python -m evals.run --dataset golden --runner both  # real API calls, about $0.12
uv run python -m src.cli usage                             # recorded spend
```

Frontend, from `frontend/`: `npm start`, `npm run build`,
`npm test -- --watch=false --browsers=ChromeHeadless`.

## Rules that are easy to break

- **Business rules live in code.** `orders/services/eligibility_service.py` is pure functions. Never
  move a rule into the prompt. Tools are thin adapters over services; routers hold no logic.
- **Both runners share everything except the loop.** A new tool goes in `agent/tools/` and
  `build_registry()`; it then works in `RawLoopRunner` and `FrameworkRunner`. Tests in
  `tests/test_agent_loops.py` run each script through both.
- **Tools never take a customer ID from the model.** The customer comes from `RunContext`.
- **Never guess an outcome.** A run ends through `respond`, or with the fallback. For actions the
  outcome is set in `chat_service` from `RunContext.effects`, not from the model's label.
- **The agent never moves money, and never closes a ticket.** Every return or refund is a
  `needs_staff` ticket; staff approve (label emailed, `awaiting_return`), and a `Refund` row is
  written only by `approval_service.inspect_return` when the shoes arrive as described. Every step
  re-checks the rules in code. This single workflow is the developer's decision and differs from the
  spec's `resolved_by_bot`; do not reintroduce it.
- **The agent offers only what its tools do.** No cancelling, exchanging, or reshipping: escalate.
- **The API key** is read only from the repo-root `.env`. Never print, log, or commit it.
  `.env.example` is the only env file in git.
- **Eval numbers** in any document are copied from `backend/evals/results/`. Never hand-edit a
  result file. Commit every run, including the bad ones.
- **`claude-haiku-5-5` rejects `temperature`.** Depth is `LLM_EFFORT`. See `DECISIONS.md`.
- **The harness is shared.** Run limits live in `agent/agent_state.py` (`RunGuard`), reply checks in
  `chat/guardrails/output_validator.py`, retries in `core/retry.py`. Both runners must use them; a
  guard added to one loop only is a bug. A run that hits a limit raises `RunStopped`.
- **Tool output is data.** Fields outsiders can write into (`internal_note`) never count as facts in
  the output validator. Order 1050's note and `data/policies/refunds.md` contain seeded injections on
  purpose; do not remove them.
- **Every outside call** (carrier, email, model) has a timeout, retries with backoff, and a typed
  error. Make one fail with `fault_injection.use("carrier:down")` in a test, or `"faults"` in an eval
  case.
- Default tests must make no API calls: use `tests/fakes.py` (scripted models, scripted analyzer) and the fixtures in
  `tests/conftest.py` (fixed clock, in-memory seeded database).
- Record deviations from the spec in `DECISIONS.md`, dated with the real date.
