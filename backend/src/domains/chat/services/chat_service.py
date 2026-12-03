"""The chat pipeline (spec section 3.2), Week 1 shape:

    validate input -> load recent turns -> ACT (agent loop) -> persist message + run trace -> respond

Query analysis and rewrite, confirmation of write actions, tickets, and output validation are Week 2.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from src.core.clock import Clock, iso_utc
from src.core.config import Settings
from src.core.exceptions import llm_error, not_found, session_not_found
from src.domains.agent.models import AgentRunRecord
from src.domains.agent.runner import AgentRun, AgentRunner, RunContext
from src.domains.chat.services import conversation_service
from src.domains.orders import repositories as order_repositories

RESPONSE_TYPES = {
    "answered": "answer",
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


def load_session(db: Session, session_id: str) -> dict:
    conversation = conversation_service.get_conversation(db, session_id)
    if conversation is None:
        raise session_not_found()
    customer = order_repositories.get_customer(db, conversation.customer_id)
    messages = conversation_service.list_messages(db, conversation.id)
    return {
        "session_id": conversation.id,
        "customer": {"id": customer.id, "name": customer.name, "email": customer.email},
        "messages": [conversation_service.message_to_dict(m) for m in messages],
        "pending_action": None,  # Week 2
    }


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
    return {
        "session_id": conversation.id,
        "run_id": run.run_id,
        "response_type": response_type,
        "outcome": run.outcome,
        "reply": run.reply,
        "standalone_query": None,  # Week 2: query analysis
        "intent": None,  # Week 2: query analysis
        "pending_action": None,  # Week 2: start_return confirmation
        "ticket": None,  # Week 2: tickets
        "exit_reason": run.exit_reason,
        "usage": run.usage(),
        "trace": run.steps if include_trace else None,
    }
