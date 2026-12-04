"""The chat pipeline (spec section 3.2):

    validate input
      -> a pending action and a clear yes / no?  resolve it in code, STOP (no model call)
      -> load recent turns -> ACT (agent loop; action tools stage a return or create a ticket)
      -> set the outcome from what the tools actually did
      -> persist message + run trace -> respond

Query analysis and rewrite, output validation, and the cost and time caps are still Week 2.
"""

from __future__ import annotations

import time

from sqlalchemy.orm import Session

from src.core.clock import Clock, iso_utc
from src.core.config import Settings
from src.core.exceptions import llm_error, not_found, session_not_found
from src.domains.agent.models import AgentRunRecord
from src.domains.agent.runner import AgentRun, AgentRunner, RunContext
from src.domains.agent.trace import TraceRecorder
from src.domains.chat.services import confirmation, conversation_service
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
        analysis=None,
        steps=run.steps,
        validation=None,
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


def run_to_dict(record: AgentRunRecord) -> dict:
    return {
        "run_id": record.id,
        "conversation_id": record.conversation_id,
        "runner": record.runner,
        "model": record.model,
        "status": record.status,
        "outcome": record.outcome,
        "exit_reason": record.exit_reason,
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


def load_session(db: Session, session_id: str, clock: Clock) -> dict:
    conversation = conversation_service.get_conversation(db, session_id)
    if conversation is None:
        raise session_not_found()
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
) -> dict:
    return {
        "session_id": conversation_id,
        "run_id": run_id,
        "response_type": response_type,
        "outcome": outcome,
        "reply": reply,
        "standalone_query": None,  # Week 2: query analysis
        "intent": None,  # Week 2: query analysis
        "pending_action": pending_to_dict(pending),
        "ticket": ticket,
        "exit_reason": exit_reason,
        "usage": usage,
        "trace": trace,
    }


def _resolve_pending(
    db: Session,
    clock: Clock,
    settings: Settings,
    conversation,
    pending: PendingAction,
    decision: str,
    include_trace: bool,
) -> dict:
    """The customer answered yes or no to a pending action. Code runs or cancels it; no model call.

    It is still a run: it gets a trace with one step, so every turn can be inspected the same way.
    """
    trace = TraceRecorder(runner="code", model="none")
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
    )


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
) -> dict:
    conversation = conversation_service.get_conversation(db, session_id)
    if conversation is None:
        raise session_not_found()
    customer = order_repositories.get_customer(db, conversation.customer_id)

    history = conversation_service.recent_history(db, conversation.id, settings.history_turns)
    conversation_service.add_message(db, conversation, "customer", message, clock)

    pending = action_service.get_pending(db, conversation.id, clock)
    decision = confirmation.classify(message) if pending else None
    if pending and decision:
        return _resolve_pending(db, clock, settings, conversation, pending, decision, include_trace)

    context = RunContext(
        customer_id=customer.id,
        customer_name=customer.name,
        message=message,
        db=db,
        clock=clock,
        settings=settings,
        history=history,
        conversation_id=conversation.id,
    )
    run = await runner.run(context)
    staged, ticket = _apply_effects(db, clock, conversation.id, run, context.effects)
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
    )
