"""The chat pipeline (spec section 3.2):

INPUT GUARD   strip control characters, check length, mask card numbers, check the session
              owner and the hourly rate cap
  -> a pending action and a clear yes / no?  resolve it in code, STOP (no model call)
ANALYZE       one structured call over the recent turns: rewrite, intent, scope, order number
  -> confirms or cancels the pending action?  resolve it in code, STOP
  -> out of scope?  the fixed refusal, STOP (the agent never sees the message)
  -> small talk?    a short direct reply, STOP
ACT           the agent loop with its guards (step, cost, and time caps, loop detection, retries,
              compaction); action tools stage a return or create a ticket
VALIDATE      inside the loop: the reply is checked against the tool results, with one repair
  -> set the outcome from what the tools actually did, not from what the model said
  -> a run that hit a limit: fallback wording plus a ticket for staff
PERSIST       message, run, analysis, validation verdict, and trace -> respond
"""

from __future__ import annotations

import time

from sqlalchemy.orm import Session

from src.core.clock import Clock, iso_utc
from src.core.config import Settings
from src.core.exceptions import llm_error, not_found, session_not_found
from src.domains.agent.agent_state import STOP_EXIT_REASONS
from src.domains.agent.models import AgentRunRecord
from src.domains.agent.runner import AgentRun, AgentRunner, RunContext
from src.domains.agent.trace import TraceRecorder
from src.domains.chat.guardrails import input_guard
from src.domains.chat.guardrails.output_validator import ValidationInput, validate_reply
from src.domains.chat.services import confirmation, conversation_service
from src.domains.chat.services.query_analysis import ORDER_INTENTS, AnalysisResult, QueryAnalyzer
from src.domains.chat.standard_responses import (
    OUT_OF_SCOPE_REFUSAL,
    SMALL_TALK_REPLY,
    STOPPED_WITH_TICKET,
)
from src.domains.orders import repositories as order_repositories
from src.domains.tickets.models import PendingAction
from src.domains.tickets.services import action_service, ticket_service
from src.domains.tickets.services.action_service import ActionError

RESPONSE_TYPES = {
    "answered": "answer",
    "confirmation_requested": "confirm_request",
    "ticket_created": "ticket_created",
    "not_found": "answer",
    "needs_clarification": "clarification",
    "out_of_scope": "refusal",
    "cannot_complete": "notice",
}


def response_type_for(run: AgentRun) -> str:
    return RESPONSE_TYPES.get(run.outcome or "", "notice")


def save_run(db: Session, run: AgentRun, conversation_id: str | None, clock: Clock) -> AgentRunRecord:
    record = AgentRunRecord(
        id=run.run_id,
        conversation_id=conversation_id,
        runner=run.runner,
        model=run.model,
        status=run.status,
        outcome=run.outcome,
        exit_reason=run.exit_reason,
        analysis=run.analysis,
        steps=run.steps,
        validation=run.validation,
        llm_calls=run.llm_calls,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cost_usd=run.cost_usd,
        latency_ms=run.latency_ms,
        created_at=clock.now(),
    )
    db.add(record)
    db.commit()
    return record


def stage_timings(analysis: dict | None, validation: dict | None, total_ms: int) -> dict:
    """Where the turn's time went: the analysis call, the agent loop, and output validation."""
    analyze = (analysis or {}).get("latency_ms") or 0
    validate = (validation or {}).get("latency_ms") or 0
    return {"analyze_ms": analyze, "act_ms": max(total_ms - analyze, 0), "validate_ms": validate}


def run_to_dict(record: AgentRunRecord) -> dict:
    return {
        "run_id": record.id,
        "conversation_id": record.conversation_id,
        "runner": record.runner,
        "model": record.model,
        "status": record.status,
        "outcome": record.outcome,
        "exit_reason": record.exit_reason,
        "analysis": record.analysis,
        "validation": record.validation,
        "timings": stage_timings(record.analysis, record.validation, record.latency_ms),
        "steps": record.steps,
        "usage": {
            "llm_calls": record.llm_calls,
            "input_tokens": record.input_tokens,
            "output_tokens": record.output_tokens,
            "cost_usd": float(record.cost_usd),
            "latency_ms": record.latency_ms,
        },
        "created_at": iso_utc(record.created_at),
    }


def get_run(db: Session, run_id: str) -> dict:
    record = db.get(AgentRunRecord, run_id)
    if record is None:
        raise not_found("Run")
    return run_to_dict(record)


def start_session(db: Session, customer_id: str, clock: Clock) -> dict:
    customer = order_repositories.get_customer(db, customer_id)
    if customer is None:
        raise not_found("Customer")
    conversation = conversation_service.create_conversation(db, customer.id, clock)
    return {
        "session_id": conversation.id,
        "customer": {"id": customer.id, "name": customer.name, "email": customer.email},
        "created_at": iso_utc(conversation.created_at),
    }


def load_session(db: Session, session_id: str, clock: Clock, customer_id: str | None = None) -> dict:
    conversation = conversation_service.get_conversation(db, session_id)
    if conversation is None:
        raise session_not_found()
    input_guard.check_session_owner(conversation, customer_id)
    customer = order_repositories.get_customer(db, conversation.customer_id)
    messages = conversation_service.list_messages(db, conversation.id)
    return {
        "session_id": conversation.id,
        "customer": {"id": customer.id, "name": customer.name, "email": customer.email},
        "messages": [conversation_service.message_to_dict(m) for m in messages],
        "pending_action": pending_to_dict(action_service.get_pending(db, conversation.id, clock)),
    }


def pending_to_dict(action: PendingAction | None) -> dict | None:
    if action is None:
        return None
    return {
        "id": action.id,
        "tool": action.tool,
        "summary": action.summary,
        "expires_at": iso_utc(action.expires_at),
    }


RETURN_STARTED = (
    "Done. I've sent your return request to our team. They review it within 2 business days and email "
    "you a prepaid return label. Your refund is paid after we receive and check the shoes. "
    "Reference {ticket}."
)
RETURN_CANCELLED = "No problem, I haven't sent the return request. Is there anything else I can help with?"
RETURN_NO_LONGER_POSSIBLE = (
    "Sorry, I couldn't send that return request: the item is no longer eligible. Nothing has been changed."
)


def _response(
    conversation_id: str,
    *,
    run_id: str | None,
    response_type: str,
    outcome: str | None,
    reply: str,
    pending: PendingAction | None,
    ticket: dict | None,
    exit_reason: str,
    usage: dict,
    trace: list | None,
    analysis: dict | None = None,
    validation: dict | None = None,
) -> dict:
    return {
        "session_id": conversation_id,
        "run_id": run_id,
        "response_type": response_type,
        "outcome": outcome,
        "reply": reply,
        "standalone_query": (analysis or {}).get("standalone_query"),
        "intent": (analysis or {}).get("intent"),
        "pending_action": pending_to_dict(pending),
        "ticket": ticket,
        "exit_reason": exit_reason,
        "usage": usage,
        "validation": validation,
        "timings": stage_timings(analysis, validation, usage.get("latency_ms", 0)),
        "trace": trace,
    }


def _record_analysis(trace: TraceRecorder, result: AnalysisResult) -> None:
    if result.status == "skipped":
        return
    trace.model = result.model
    output = (
        result.analysis.model_dump() if result.analysis else {"note": "continuing with the original message"}
    )
    trace.add_analysis(
        output,
        model=result.model,
        status=result.status,
        error=result.error,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cost_usd=result.cost_usd,
        latency_ms=result.latency_ms,
    )


def _merge_pre_steps(run: AgentRun, pre: TraceRecorder) -> None:
    """Put the steps that ran before the agent (input guard, analysis) at the front of its trace."""
    run.agent_llm_calls = run.llm_calls
    run.steps = [*pre.steps, *run.steps]
    for number, step in enumerate(run.steps, start=1):
        step["step"] = number
    run.llm_calls += pre.llm_calls
    run.input_tokens += pre.input_tokens
    run.output_tokens += pre.output_tokens
    run.cost_usd = round(run.cost_usd + pre.cost_usd, 6)
    run.latency_ms += sum(s["latency_ms"] or 0 for s in pre.steps)


def _code_reply(
    db: Session,
    clock: Clock,
    conversation,
    pre: TraceRecorder,
    *,
    outcome: str,
    response_type: str,
    reply: str,
    analysis: dict | None,
    include_trace: bool,
) -> dict:
    """A turn answered by code after analysis (refusal, small talk): no agent run, but still a saved run."""
    run = pre.finish(outcome=outcome, exit_reason="completed", reply=reply)
    run.runner, run.analysis, run.agent_llm_calls = "code", analysis, 0
    run.latency_ms = max(run.latency_ms, (analysis or {}).get("latency_ms") or 0)
    save_run(db, run, conversation.id, clock)
    conversation_service.add_message(
        db, conversation, "assistant", reply, clock, response_type=response_type, run_id=run.run_id
    )
    return _response(
        conversation.id,
        run_id=run.run_id,
        response_type=response_type,
        outcome=outcome,
        reply=reply,
        pending=action_service.get_pending(db, conversation.id, clock),
        ticket=None,
        exit_reason="completed",
        usage=run.usage(),
        trace=run.steps if include_trace else None,
        analysis=analysis,
    )


def _resolve_pending(
    db: Session,
    clock: Clock,
    settings: Settings,
    conversation,
    pending: PendingAction,
    decision: str,
    include_trace: bool,
    trace: TraceRecorder,
    analysis: dict | None = None,
) -> dict:
    """The customer answered yes or no to a pending action. Code runs or cancels it.

    A plain "yes" or "no" is recognised by a phrase list with no model call; other wordings are
    recognised by query analysis. Either way it is a run with a trace, like every other turn.
    """
    started = time.perf_counter()
    step_input = {
        "pending_action_id": pending.id,
        "tool": pending.tool,
        "decision": decision,
        **pending.input,
    }
    ticket = None
    error = None
    if decision == "cancel":
        action_service.cancel_pending(db, pending)
        response_type, outcome, reply = "answer", "answered", RETURN_CANCELLED
        output = {"status": "cancelled"}
    else:
        try:
            created = action_service.confirm_return(db, clock, settings, pending)
            ticket = ticket_service.ticket_brief(created)
            response_type, outcome = "ticket_created", "ticket_created"
            reply = RETURN_STARTED.format(ticket=created.ticket_number)
            output = {"status": "ticket_created", **ticket}
        except ActionError as exc:
            response_type, outcome, reply = "notice", "cannot_complete", RETURN_NO_LONGER_POSSIBLE
            error = exc.code
            output = {"error": exc.code, "hint": exc.hint}
    trace.add_tool_call(
        name="resolve_pending_action",
        tool_input=step_input,
        output=output,
        status="error" if error else "ok",
        error=error,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
    run = trace.finish(outcome=outcome, exit_reason="completed", reply=reply, reason_code=error)
    run.runner, run.analysis, run.agent_llm_calls = "code", analysis, 0
    save_run(db, run, conversation.id, clock)
    conversation_service.add_message(
        db, conversation, "assistant", reply, clock, response_type=response_type, run_id=run.run_id
    )
    return _response(
        conversation.id,
        run_id=run.run_id,
        response_type=response_type,
        outcome=outcome,
        reply=reply,
        pending=None,
        ticket=ticket,
        exit_reason="completed",
        usage=run.usage(),
        trace=run.steps if include_trace else None,
        analysis=analysis,
    )


def _small_talk_reply(direct_reply: str | None, clock: Clock) -> str:
    """The analyzer's one-line reply, used only if it is short and states no facts or claims."""
    if direct_reply and len(direct_reply) <= 300:
        verdict = validate_reply(
            direct_reply,
            ValidationInput(
                customer_text="", history_text="", tool_results=[], today=clock.now().date(), window_days=()
            ),
        )
        if not verdict.issues:
            return direct_reply
    return SMALL_TALK_REPLY


def _handle_stop(
    db: Session, clock: Clock, conversation, customer, run: AgentRun, message: str, ticket, staged
):
    """A run that hit a limit: fallback wording, and a ticket for staff unless the tools already
    left the customer with one (or with a return waiting for their yes)."""
    run.outcome = "cannot_complete"
    if ticket is not None or staged is not None:
        return ticket
    ticket, _ = ticket_service.system_failure_ticket(
        db,
        clock,
        customer_id=customer.id,
        customer_name=customer.name,
        conversation_id=conversation.id,
        summary=f"The chat assistant stopped before finishing this turn ({run.exit_reason}). "
        f'The customer wrote: "{message[:400]}"',
    )
    run.reply = STOPPED_WITH_TICKET.format(ticket=ticket.ticket_number)
    return ticket


def _apply_effects(db: Session, clock: Clock, conversation_id: str, run: AgentRun, effects: list[dict]):
    """Set the outcome from what the action tools did, not from what the model said they did."""
    pending = action_service.get_pending(db, conversation_id, clock)
    staged = pending is not None and any(
        e["type"] == "pending_action" and e["id"] == pending.id for e in effects
    )
    ticket_numbers = [e["ticket_number"] for e in effects if e["type"] == "ticket"]
    created_now = any(e["type"] == "ticket" and e.get("created") for e in effects)
    ticket = ticket_service.get_by_number(db, ticket_numbers[-1]) if ticket_numbers else None

    if run.exit_reason == "completed":
        if staged:
            run.outcome = "confirmation_requested"
            if "?" not in run.reply:
                run.reply = f"{run.reply}\n\nShall I go ahead? Reply yes to confirm or no to cancel."
        elif ticket is not None and created_now:
            run.outcome = "ticket_created"
            if ticket.ticket_number not in run.reply:
                run.reply = f"{run.reply}\n\nYour reference is {ticket.ticket_number}."
        elif run.outcome in ("confirmation_requested", "ticket_created"):
            # The model claimed an action that did not happen.
            run.outcome = "answered"
    return (pending if staged else None), ticket


async def handle_message(
    db: Session,
    runner: AgentRunner,
    clock: Clock,
    settings: Settings,
    session_id: str,
    message: str,
    include_trace: bool = False,
    analyzer: QueryAnalyzer | None = None,
    customer_id: str | None = None,
) -> dict:
    """`analyzer=None` skips query analysis: the agent gets the customer's message as it is."""
    conversation = conversation_service.get_conversation(db, session_id)
    if conversation is None:
        raise session_not_found()
    input_guard.check_session_owner(conversation, customer_id)
    clean = input_guard.clean_message(message)
    input_guard.check_rate(db, conversation.id, clock, settings)
    message = clean.text  # card-like numbers are masked from here on: storage, model, trace
    customer = order_repositories.get_customer(db, conversation.customer_id)

    history = conversation_service.recent_history(db, conversation.id, settings.history_turns)
    conversation_service.add_message(db, conversation, "customer", message, clock)

    pre = TraceRecorder(runner="code", model="none")  # steps that run before the agent
    if clean.cards_masked or clean.control_chars_removed:
        pre.add_guard("input_guard", detail=clean.to_dict())

    pending = action_service.get_pending(db, conversation.id, clock)
    decision = confirmation.classify(message) if pending else None
    if pending and decision:
        return _resolve_pending(db, clock, settings, conversation, pending, decision, include_trace, pre)

    result = (
        await analyzer.analyze(history, message, pending.summary if pending else None)
        if analyzer
        else AnalysisResult(None, "skipped")
    )
    _record_analysis(pre, result)
    analysis = result.analysis  # None when skipped or failed: carry on with the original message
    analysis_dict = result.to_dict()
    if analysis is not None:
        if pending and analysis.intent in ("confirm_action", "cancel_action"):
            decision = "confirm" if analysis.intent == "confirm_action" else "cancel"
            return _resolve_pending(
                db, clock, settings, conversation, pending, decision, include_trace, pre, analysis_dict
            )
        if not analysis.in_scope:
            return _code_reply(
                db, clock, conversation, pre, outcome="out_of_scope", response_type="refusal",
                reply=OUT_OF_SCOPE_REFUSAL, analysis=analysis_dict, include_trace=include_trace,
            )  # fmt: skip
        if analysis.intent == "small_talk":
            return _code_reply(
                db, clock, conversation, pre, outcome="answered", response_type="answer",
                reply=_small_talk_reply(analysis.direct_reply, clock), analysis=analysis_dict,
                include_trace=include_trace,
            )  # fmt: skip

    context = RunContext(
        customer_id=customer.id,
        customer_name=customer.name,
        message=message,
        db=db,
        clock=clock,
        settings=settings,
        history=history,
        conversation_id=conversation.id,
        standalone_query=analysis.standalone_query if analysis else None,
        preload_orders=bool(analysis and analysis.intent in ORDER_INTENTS and not analysis.order_number),
    )
    run = await runner.run(context)
    run.analysis = analysis_dict
    _merge_pre_steps(run, pre)
    staged, ticket = _apply_effects(db, clock, conversation.id, run, context.effects)
    if run.exit_reason in STOP_EXIT_REASONS:
        ticket = _handle_stop(db, clock, conversation, customer, run, message, ticket, staged)
    save_run(db, run, conversation.id, clock)

    if run.exit_reason == "model_error":
        # The trace is saved; the client gets a typed error instead of a made-up reply.
        raise llm_error(
            run.reason_code or "LLM_ERROR", "The assistant could not reach the model. Please try again."
        )

    response_type = response_type_for(run)
    conversation_service.add_message(
        db, conversation, "assistant", run.reply, clock, response_type=response_type, run_id=run.run_id
    )
    return _response(
        conversation.id,
        run_id=run.run_id,
        response_type=response_type,
        outcome=run.outcome,
        reply=run.reply,
        # A pending action from an earlier turn is still shown until it is answered or replaced.
        pending=staged or action_service.get_pending(db, conversation.id, clock),
        ticket=ticket_service.ticket_brief(ticket) if ticket else None,
        exit_reason=run.exit_reason,
        usage=run.usage(),
        trace=run.steps if include_trace else None,
        analysis=analysis_dict,
        validation=run.validation,
    )
