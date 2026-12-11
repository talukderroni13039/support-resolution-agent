"""The chat pipeline around the agent: input guard, query analysis, scope, and what happens when a
run is stopped. Scripted model and scripted analyzer; no API calls."""

from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import select

from src.core.exceptions import ApiError
from src.domains.agent.models import AgentRunRecord
from src.domains.agent.raw_loop_runner import RawLoopRunner
from src.domains.chat.guardrails.input_guard import clean_message, normalize_order_number
from src.domains.chat.guardrails.redaction import CARD_MASK
from src.domains.chat.models import Message
from src.domains.chat.services import chat_service
from src.domains.chat.standard_responses import OUT_OF_SCOPE_REFUSAL, SMALL_TALK_REPLY
from src.domains.tickets.models import PendingAction, Ticket
from tests.fakes import ScriptedAnalyzer, ScriptedChatModel, analysis, call, respond
from tests.test_tickets import RETURN_SCRIPT

HELLO = [[respond("answered", "Happy to help.")]]


@pytest.fixture
def chat(db, clock, settings):
    """Send one message through the pipeline. Returns (response, model) so a test can inspect both."""
    session_id = chat_service.start_session(db, "cus_maya", clock)["session_id"]

    async def send(message: str, script: list = HELLO, analyzer=None, **overrides):
        model = ScriptedChatModel(script)
        data = await chat_service.handle_message(
            db, RawLoopRunner(model), clock, dataclasses.replace(settings, **overrides), session_id, message,
            include_trace=True, analyzer=analyzer,
        )  # fmt: skip
        return data, model

    send.session_id = session_id
    return send


def step_names(data: dict) -> list[str]:
    return [s["name"] for s in data["trace"]]


# --- input guard ----------------------------------------------------------------------------------


def test_clean_message_strips_control_characters_and_masks_cards():
    clean = clean_message("  hi\x00 there\u200b, card 4111 1111 1111 1111 and 4111-1111-1111-1111  ")
    assert clean.text == f"hi there, card {CARD_MASK} and {CARD_MASK}"
    assert (clean.cards_masked, clean.control_chars_removed) == (2, 2)
    assert clean_message("order 1042, phone 555 0199").cards_masked == 0  # short numbers are left alone


@pytest.mark.parametrize("bad", ["", "   ", "\x00\x01", "x" * 2001])
def test_empty_or_overlong_messages_are_rejected(bad):
    with pytest.raises(ApiError) as error:
        clean_message(bad)
    assert error.value.status_code == 422


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("#1042", "1042"),
        ("order 1042", "1042"),
        (" 1042 ", "1042"),
        ("abc", None),
        ("12", None),
        (None, None),
    ],
)
def test_order_numbers_are_normalised(raw, expected):
    assert normalize_order_number(raw) == expected


async def test_a_card_number_never_reaches_the_model_or_the_database(chat, db):
    data, model = await chat("Refund my card 4111 1111 1111 1111 please")
    sent = str(model.requests[0]["messages"])
    stored = "\n".join(db.scalars(select(Message.content)))
    assert "4111" not in sent and "4111" not in stored and "4111" not in str(data["trace"])
    assert CARD_MASK in sent and CARD_MASK in stored
    assert step_names(data)[0] == "input_guard"


async def test_the_hourly_message_cap_returns_429(chat):
    await chat("one", session_max_messages_per_hour=2)
    await chat("two", session_max_messages_per_hour=2)
    with pytest.raises(ApiError) as error:
        await chat("three", session_max_messages_per_hour=2)
    assert (error.value.status_code, error.value.code) == (429, "RATE_LIMITED")


async def test_a_session_cannot_be_used_by_another_customer(db, clock, settings, chat):
    for call_it in (
        lambda: chat_service.handle_message(
            db,
            RawLoopRunner(ScriptedChatModel(HELLO)),
            clock,
            settings,
            chat.session_id,
            "hi",
            customer_id="cus_lina",
        ),  # fmt: skip
    ):
        with pytest.raises(ApiError) as error:
            await call_it()
        assert (error.value.status_code, error.value.code) == (403, "SESSION_FORBIDDEN")
    with pytest.raises(ApiError):
        chat_service.load_session(db, chat.session_id, clock, "cus_lina")
    assert chat_service.load_session(db, chat.session_id, clock, "cus_maya")["messages"] == []


# --- query analysis -------------------------------------------------------------------------------


async def test_out_of_scope_gets_the_fixed_refusal_and_the_agent_never_runs(chat, db):
    analyzer = ScriptedAnalyzer([analysis("out_of_scope", "What is the capital of France?")])
    data, model = await chat("Capital of France?", analyzer=analyzer)
    assert (data["outcome"], data["response_type"], data["reply"]) == (
        "out_of_scope", "refusal", OUT_OF_SCOPE_REFUSAL,
    )  # fmt: skip
    assert model.requests == []
    assert step_names(data) == ["query_analysis"]
    assert (data["usage"]["llm_calls"], data["usage"]["agent_llm_calls"]) == (1, 0)
    record = db.scalars(select(AgentRunRecord)).one()
    assert record.analysis["intent"] == "out_of_scope" and record.outcome == "out_of_scope"


async def test_small_talk_is_answered_without_the_agent(chat):
    analyzer = ScriptedAnalyzer([analysis("small_talk", "hi", direct_reply="Hi! How can I help today?")])
    data, model = await chat("hi", analyzer=analyzer)
    assert (data["outcome"], data["reply"]) == ("answered", "Hi! How can I help today?")
    assert model.requests == []


async def test_a_small_talk_reply_that_states_facts_is_replaced_by_code_wording(chat):
    risky = analysis("small_talk", "thanks", direct_reply="You're welcome! Your refund has been issued.")
    data, _ = await chat("thanks", analyzer=ScriptedAnalyzer([risky]))
    assert data["reply"] == SMALL_TALK_REPLY


async def test_the_rewrite_goes_to_the_agent_next_to_the_customers_words(chat):
    rewrite = "Can sale items from order 1042 be returned?"
    analyzer = ScriptedAnalyzer([analysis("policy_question", rewrite, order_number="1042")])
    data, model = await chat("and for sale items?", analyzer=analyzer)
    first_message = model.requests[0]["messages"][-1]["content"]
    assert first_message.startswith("and for sale items?") and rewrite in first_message
    assert (data["standalone_query"], data["intent"]) == (rewrite, "policy_question")
    assert data["trace"][0]["type"] == "analysis" and [s["step"] for s in data["trace"]] == [1, 2, 3]
    assert (data["usage"]["llm_calls"], data["usage"]["agent_llm_calls"]) == (2, 1)
    assert analyzer.requests[0]["message"] == "and for sale items?"


async def test_orders_are_preloaded_when_no_order_was_named(chat):
    analyzer = ScriptedAnalyzer([analysis("refund_request", "I want a refund.")])
    script = [[respond("needs_clarification", "Which order is this about: 1042 or 1088?")]]
    data, model = await chat("I want a refund", script=script, analyzer=analyzer)
    assert step_names(data)[:2] == ["query_analysis", "list_customer_orders"]
    assert "1088" in model.requests[0]["messages"][-1]["content"]  # the model starts with the list
    assert data["outcome"] == "needs_clarification"


async def test_no_preload_when_the_order_is_known(chat):
    analyzer = ScriptedAnalyzer([analysis("order_status", "Where is order 1088?", order_number="1088")])
    data, _ = await chat("where is 1088", analyzer=analyzer)
    assert "list_customer_orders" not in step_names(data)


async def test_a_failed_analysis_does_not_stop_the_chat(chat):
    data, model = await chat(
        "Where is order 1088?", analyzer=ScriptedAnalyzer(["APITimeoutError: timed out"])
    )
    assert data["outcome"] == "answered" and len(model.requests) == 1
    assert (data["trace"][0]["name"], data["trace"][0]["status"]) == ("query_analysis", "error")
    assert data["intent"] is None


async def test_a_confirmation_in_other_words_is_recognised_by_analysis(chat, db):
    await chat("Return order 1042, unworn", script=RETURN_SCRIPT)
    assert db.scalars(select(PendingAction)).one().status == "pending"
    analyzer = ScriptedAnalyzer([analysis("confirm_action", "Go ahead with the return for order 1042.")])
    data, model = await chat("that works for me, send it over", analyzer=analyzer)
    assert model.requests == []  # code ran the action; the agent was not asked
    assert data["outcome"] == "ticket_created" and data["ticket"]["status"] == "needs_staff"
    assert db.scalars(select(PendingAction)).one().status == "confirmed"
    assert "return" in analyzer.requests[0]["pending"].lower()


async def test_confirm_intent_without_a_pending_action_goes_to_the_agent(chat, db):
    analyzer = ScriptedAnalyzer([analysis("confirm_action", "yes please")])
    data, model = await chat("yes please do it", analyzer=analyzer)
    assert len(model.requests) == 1 and db.scalars(select(Ticket)).all() == []


# --- a stopped run --------------------------------------------------------------------------------

LOOP = [[call("get_order", order_number="1042")]]


async def test_a_stopped_run_apologises_and_leaves_a_ticket_for_staff(chat, db):
    data, _ = await chat("Where is order 1042?", script=LOOP)
    assert (data["exit_reason"], data["outcome"]) == ("loop_detected", "cannot_complete")
    ticket = db.scalars(select(Ticket)).one()
    assert (ticket.type, ticket.status) == ("system_failure", "needs_staff")
    assert "loop_detected" in ticket.summary and "Where is order 1042?" in ticket.summary
    assert ticket.ticket_number in data["reply"] and data["ticket"]["ticket_number"] == ticket.ticket_number
    record = db.scalars(select(AgentRunRecord)).one()
    assert record.exit_reason == "loop_detected" and record.steps[-1]["name"] == "run_stopped"

    again, _ = await chat("Hello? Where is it?", script=LOOP)
    assert again["ticket"]["ticket_number"] == ticket.ticket_number  # one ticket, not one per failure
    assert len(db.scalars(select(Ticket)).all()) == 1


async def test_step_cap_stops_cleanly_with_the_fallback_and_a_saved_trace(chat, db):
    script = [
        [call("get_order", order_number="1042")],
        [call("get_order", order_number="1088")],
        [call("list_customer_orders")],
    ]
    data, model = await chat("Tell me everything", script=script, run_max_steps=3)
    assert (data["exit_reason"], data["outcome"]) == ("max_steps", "cannot_complete")
    assert len(model.requests) == 3 and "Sorry" in data["reply"]
    record = db.scalars(select(AgentRunRecord)).one()
    assert (record.exit_reason, record.llm_calls) == ("max_steps", 3)
    assert [s["type"] for s in record.steps].count("model_call") == 3
