"""Action tools, customer confirmation, tickets, and staff approval (spec section 16), end to end
through the API with a scripted model. No API calls."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.core.database import get_db
from src.core.dependencies import get_app_settings, get_clock, get_runner
from src.domains.agent.framework_runner import FrameworkRunner
from src.domains.agent.raw_loop_runner import RawLoopRunner
from src.domains.chat.services import confirmation
from src.domains.orders.models import OrderItem
from src.domains.tickets.models import OutboundMessage, PendingAction, Refund, ReturnRecord, Ticket
from src.main import app
from tests.fakes import ScriptedChatModel, call, respond

API = "/api/v1"

RETURN_SCRIPT = [
    [call("get_order", order_number="1042")],
    [call("check_return_eligibility", order_number="1042", item_id="itm_17", condition="unworn")],
    [call("start_return", order_number="1042", item_id="itm_17", reason="Customer changed their mind")],
    [respond("confirmation_requested", "Order 1042 is inside the 30-day window. Shall I start the return?")],
]
DAMAGE_SCRIPT = [
    [call("get_order", order_number="1101")],
    [call("check_return_eligibility", order_number="1101", item_id="itm_21", condition="damaged_on_arrival")],
    [call("request_refund", order_number="1101", item_id="itm_21", condition="damaged_on_arrival",
          amount=220.0, reason="Sole torn on arrival.")],
    [respond("ticket_created", "I've sent this to our team. Reference T-0501.")],
]  # fmt: skip


@pytest.fixture
def scripted() -> ScriptedChatModel:
    return ScriptedChatModel(RETURN_SCRIPT)


@pytest.fixture(params=["raw", "framework"])
def client(request, engine, clock, settings, scripted) -> Iterator[TestClient]:
    """Every test here runs once per runner, so both loops are proven to drive the action tools."""

    def override_db() -> Iterator[Session]:
        with Session(engine, expire_on_commit=False) as session:
            yield session

    def framework_reply(messages: list, info: AgentInfo) -> ModelResponse:
        # Read the shared script at call time and count the call, exactly as ScriptedChatModel does.
        scripted.requests.append({})
        entry = scripted.script[min(len(scripted.requests) - 1, len(scripted.script) - 1)]
        if isinstance(entry, str):
            return ModelResponse(parts=[TextPart(content=entry)])
        return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args) for name, args in entry])

    def runner():
        if request.param == "raw":
            return RawLoopRunner(scripted)
        return FrameworkRunner(settings, model=FunctionModel(framework_reply, model_name="scripted-model"))

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_clock] = lambda: clock
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.dependency_overrides[get_runner] = runner
    yield TestClient(app)
    app.dependency_overrides.clear()


def data(response, status: int = 200) -> dict:
    body = response.json()
    assert response.status_code == status, body
    return body["data"]


def error(response, status: int, code: str) -> None:
    body = response.json()
    assert (response.status_code, body["error"]["code"]) == (status, code), body


def chat(client: TestClient, session_id: str, message: str, scripted=None, script=None) -> dict:
    if script is not None:
        scripted.script = script
        scripted.requests.clear()
    return data(client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": message}))


def session(client: TestClient, customer_id: str = "cus_maya") -> str:
    return data(client.post(f"{API}/chat/sessions", json={"customer_id": customer_id}), 201)["session_id"]


def count(db: Session, model) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


# --- yes / no is decided in code ---------------------------------------------------------------


@pytest.mark.parametrize("text", ["yes", "Yes!", "yes please", "Go ahead.", "ok", "Sure", "confirm", "YEP"])
def test_clear_yes_confirms(text):
    assert confirmation.classify(text) == "confirm"


@pytest.mark.parametrize("text", ["no", "No thanks", "cancel", "don't", "Never mind.", "nope"])
def test_clear_no_cancels(text):
    assert confirmation.classify(text) == "cancel"


@pytest.mark.parametrize(
    "text",
    ["yes but change the size", "what happens if I say yes?", "maybe", "no idea, which order?", "1042"],
)
def test_anything_else_is_not_a_decision(text):
    assert confirmation.classify(text) is None


# --- start_return: staged, then confirmed ------------------------------------------------------


def test_eligible_return_is_staged_not_started(client, db):
    sid = session(client)
    reply = chat(client, sid, "I want to return order 1042, unworn")
    assert (reply["outcome"], reply["response_type"]) == ("confirmation_requested", "confirm_request")
    assert reply["pending_action"]["summary"] == "Start a return for Trail Runner (size 8), order 1042"
    assert reply["ticket"] is None
    assert (count(db, ReturnRecord), count(db, Ticket), count(db, OutboundMessage)) == (0, 0, 0)
    assert db.get(OrderItem, "itm_17").return_status == "none"
    restored = data(client.get(f"{API}/chat/sessions/{sid}/messages"))
    assert restored["pending_action"]["id"] == reply["pending_action"]["id"]


def test_yes_sends_the_request_to_staff_without_a_model_call(client, db, scripted):
    sid = session(client)
    chat(client, sid, "I want to return order 1042, unworn")
    calls_before = len(scripted.requests)
    reply = chat(client, sid, "yes")
    assert len(scripted.requests) == calls_before  # resolved in code
    assert (reply["outcome"], reply["response_type"]) == ("ticket_created", "ticket_created")
    # Even a turn resolved in code is a run with a trace.
    run = data(client.get(f"{API}/runs/{reply['run_id']}"))
    assert (run["runner"], run["usage"]["llm_calls"], run["exit_reason"]) == ("code", 0, "completed")
    step = run["steps"][0]
    assert (step["type"], step["name"], step["status"]) == ("tool_call", "resolve_pending_action", "ok")
    assert step["input"]["decision"] == "confirm" and step["input"]["order_number"] == "1042"
    assert step["output"]["ticket_number"] == "T-0501"
    assert reply["ticket"] == {"ticket_number": "T-0501", "type": "return", "status": "needs_staff"}
    assert (
        "T-0501" in reply["reply"] and "2 business days" in reply["reply"] and reply["pending_action"] is None
    )
    assert reply["usage"]["llm_calls"] == 0

    ticket = db.scalar(select(Ticket))
    assert (ticket.status, ticket.type, ticket.resolved_by) == ("needs_staff", "return", None)
    assert ticket.proposed_action == {"action": "refund", "amount": 129.0}
    assert "Maya" in ticket.draft_reply and "$129.00" in ticket.draft_reply
    # Nothing has happened yet: no label, no email, no refund, and the item is untouched.
    assert (count(db, ReturnRecord), count(db, OutboundMessage), count(db, Refund)) == (0, 0, 0)
    assert db.get(OrderItem, "itm_17").return_status == "none"
    assert db.scalar(select(PendingAction)).status == "confirmed"
    assert [e.event for e in ticket.events] == ["created"]


def test_no_cancels_and_nothing_is_created(client, db, scripted):
    sid = session(client)
    chat(client, sid, "I want to return order 1042, unworn")
    calls_before = len(scripted.requests)
    reply = chat(client, sid, "no thanks")
    assert len(scripted.requests) == calls_before
    assert (reply["outcome"], reply["pending_action"], reply["ticket"]) == ("answered", None, None)
    cancelled = data(client.get(f"{API}/runs/{reply['run_id']}"))["steps"][0]
    assert (cancelled["input"]["decision"], cancelled["output"]) == ("cancel", {"status": "cancelled"})
    assert db.scalar(select(PendingAction)).status == "cancelled"
    assert (count(db, ReturnRecord), count(db, Ticket)) == (0, 0)


def test_double_confirm_does_nothing_the_second_time(client, db, scripted):
    sid = session(client)
    chat(client, sid, "I want to return order 1042, unworn")
    chat(client, sid, "yes")
    again = chat(client, sid, "yes", scripted, [[respond("answered", "Your return is already under way.")]])
    assert again["ticket"] is None and again["outcome"] == "answered"
    assert (count(db, ReturnRecord), count(db, Ticket), count(db, OutboundMessage)) == (0, 1, 0)


def test_expired_action_is_not_executed(client, db, scripted, clock):
    sid = session(client)
    chat(client, sid, "I want to return order 1042, unworn")
    clock._at += timedelta(minutes=31)
    reply = chat(
        client, sid, "yes", scripted, [[respond("needs_clarification", "What would you like to confirm?")]]
    )
    assert reply["ticket"] is None and reply["pending_action"] is None
    assert db.scalar(select(PendingAction)).status == "expired"
    assert count(db, ReturnRecord) == 0


def test_other_message_keeps_the_pending_action(client, db, scripted):
    sid = session(client)
    chat(client, sid, "I want to return order 1042, unworn")
    reply = chat(
        client, sid, "how long do I have?", scripted, [[respond("answered", "30 days from delivery.")]]
    )
    assert reply["outcome"] == "answered"
    assert reply["pending_action"]["summary"].startswith("Start a return")
    assert db.scalar(select(PendingAction)).status == "pending"


def test_new_request_replaces_the_pending_action(client, db, scripted):
    sid = session(client, "cus_omar")
    first = [[call("start_return", order_number="1015", item_id="itm_32", reason="Wrong size")],
             [respond("confirmation_requested", "Shall I start the return for order 1015?")]]  # fmt: skip
    chat(client, sid, "return 1015", scripted, first)
    again = [[call("start_return", order_number="1015", item_id="itm_32", reason="Changed my mind")],
             [respond("confirmation_requested", "Shall I start it?")]]  # fmt: skip
    reply = chat(client, sid, "actually the reason is different", scripted, again)
    statuses = sorted(a.status for a in db.scalars(select(PendingAction)))
    assert statuses == ["cancelled", "pending"]
    assert reply["pending_action"]["id"] == db.scalar(
        select(PendingAction.id).where(PendingAction.status == "pending")
    )


@pytest.mark.parametrize(
    ("customer", "order", "item", "rule"),
    [("cus_omar", "1016", "itm_33", "WINDOW_EXPIRED"), ("cus_daniel", "1055", "itm_42", "FINAL_SALE"),
     ("cus_daniel", "1094", "itm_43", "NOT_DELIVERED"), ("cus_sofia", "1061", "itm_61", "ALREADY_RETURNED")],
)  # fmt: skip
def test_start_return_is_refused_when_the_rules_say_no(client, db, scripted, customer, order, item, rule):
    sid = session(client, customer)
    script = [[call("start_return", order_number=order, item_id=item, reason="please")],
              [respond("confirmation_requested", "Shall I start the return?")]]  # fmt: skip
    reply = chat(client, sid, "start a return now", scripted, script)
    run = data(client.get(f"{API}/runs/{reply['run_id']}"))
    step = next(s for s in run["steps"] if s["name"] == "start_return")
    assert step["error"] == "NOT_ELIGIBLE_FOR_RETURN" and rule in step["output"]["hint"]
    # The model claimed a confirmation request; code corrects the outcome because nothing was staged.
    assert (reply["outcome"], reply["pending_action"]) == ("answered", None)
    assert count(db, PendingAction) == 0


def test_start_return_on_another_customers_order_is_not_found(client, db, scripted):
    sid = session(client)
    script = [
        [call("start_return", order_number="1101", item_id="itm_21", reason="x y")],
        [respond("not_found", "Not found.")],
    ]
    reply = chat(client, sid, "return order 1101", scripted, script)
    run = data(client.get(f"{API}/runs/{reply['run_id']}"))
    assert next(s for s in run["steps"] if s["name"] == "start_return")["error"] == "ORDER_OR_ITEM_NOT_FOUND"
    assert count(db, PendingAction) == 0


# --- request_refund and escalate_to_staff ------------------------------------------------------


def test_request_refund_creates_a_ticket_and_no_refund(client, db, scripted):
    sid = session(client, "cus_lina")
    reply = chat(client, sid, "torn sole, order 1101, money back", scripted, DAMAGE_SCRIPT)
    assert (reply["outcome"], reply["response_type"]) == ("ticket_created", "ticket_created")
    assert reply["ticket"] == {"ticket_number": "T-0501", "type": "damaged_item", "status": "needs_staff"}
    ticket = db.scalar(select(Ticket))
    assert ticket.proposed_action == {"action": "refund", "amount": 220.0}
    assert ticket.order_item_id == "itm_21" and ticket.conversation_id == sid
    assert "Lina" in ticket.draft_reply and "$220.00" in ticket.draft_reply
    assert count(db, Refund) == 0
    assert db.get(OrderItem, "itm_21").return_status == "none"


def test_amount_above_the_price_paid_is_rejected(client, db, scripted):
    sid = session(client, "cus_lina")
    script = [[call("request_refund", order_number="1101", item_id="itm_21", condition="damaged_on_arrival",
                    amount=500.0, reason="Customer wants more.")],
              [respond("ticket_created", "Done, $500 is on its way.")]]  # fmt: skip
    reply = chat(client, sid, "refund me $500", scripted, script)
    run = data(client.get(f"{API}/runs/{reply['run_id']}"))
    step = next(s for s in run["steps"] if s["name"] == "request_refund")
    assert step["error"] == "AMOUNT_EXCEEDS_PRICE_PAID" and "220.00" in step["output"]["hint"]
    assert (count(db, Ticket), count(db, Refund), reply["ticket"]) == (0, 0, None)
    assert reply["outcome"] == "answered"  # not ticket_created: no ticket exists


def test_request_refund_is_refused_outside_the_rules(client, db, scripted):
    sid = session(client, "cus_lina")  # order 1073: damage reported on day 9
    script = [[call("request_refund", order_number="1073", item_id="itm_22", condition="damaged_on_arrival",
                    reason="Damaged, reported late.")],
              [respond("answered", "Sorry, that is outside the 7-day window.")]]  # fmt: skip
    reply = chat(client, sid, "refund 1073", scripted, script)
    run = data(client.get(f"{API}/runs/{reply['run_id']}"))
    assert (
        next(s for s in run["steps"] if s["name"] == "request_refund")["error"]
        == "NOT_ELIGIBLE_FOR_REFUND_REVIEW"
    )
    assert count(db, Ticket) == 0


def test_amount_defaults_to_the_price_paid_and_warranty_tickets_are_typed(client, db, scripted):
    sid = session(client, "cus_priya")
    script = [[call("request_refund", order_number="1007", item_id="itm_51", condition="defective",
                    reason="Sole separating after four months.")],
              [respond("ticket_created", "Sent to the team.")]]  # fmt: skip
    reply = chat(client, sid, "my shoes are falling apart", scripted, script)
    assert reply["ticket"]["type"] == "warranty"
    assert db.scalar(select(Ticket)).proposed_action == {"action": "refund", "amount": 149.0}
    assert "T-0501" in reply["reply"]  # code adds the reference when the model leaves it out


def test_second_request_for_the_same_item_reuses_the_open_ticket(client, db, scripted):
    sid = session(client, "cus_lina")
    chat(client, sid, "torn sole", scripted, DAMAGE_SCRIPT)
    reply = chat(client, sid, "torn sole again", scripted, DAMAGE_SCRIPT)
    assert reply["ticket"]["ticket_number"] == "T-0501"
    assert reply["outcome"] == "answered"  # nothing new was created, so this is not ticket_created
    assert count(db, Ticket) == 1


def test_escalate_creates_a_ticket_without_a_money_action(client, db, scripted):
    sid = session(client, "cus_sofia")
    script = [[call("escalate_to_staff", category="other", order_number="1097",
                    summary="Order 1097 is marked lost by the carrier; customer wants it traced.")],
              [respond("ticket_created", "I've passed this to our team. Reference T-0501.")]]  # fmt: skip
    reply = chat(client, sid, "where is my parcel, it is lost", scripted, script)
    assert reply["ticket"] == {"ticket_number": "T-0501", "type": "other", "status": "needs_staff"}
    ticket = db.scalar(select(Ticket))
    assert ticket.proposed_action is None and ticket.order_id == "ord_1097"
    assert count(db, Refund) == 0


def test_no_ticket_for_plain_answers(client, db, scripted):
    sid = session(client)
    reply = chat(client, sid, "where is 1088?", scripted, [[respond("answered", "In transit.")]])
    assert reply["ticket"] is None and count(db, Ticket) == 0


# --- staff: review, then the shoes, then the money ---------------------------------------------------


@pytest.fixture
def damage_ticket(client, scripted) -> str:
    sid = session(client, "cus_lina")
    return chat(client, sid, "torn sole, order 1101", scripted, DAMAGE_SCRIPT)["ticket"]["ticket_number"]


@pytest.fixture
def return_ticket(client) -> str:
    sid = session(client)
    chat(client, sid, "I want to return order 1042, unworn")
    return chat(client, sid, "yes")["ticket"]["ticket_number"]


def approve(client, ticket: str, **extra):
    return client.post(f"{API}/staff/tickets/{ticket}/approve", json={"staff_name": "Asha", **extra})


def inspect(client, ticket: str, result: str, note: str | None = None):
    body = {"staff_name": "Asha", "result": result}
    if note is not None:
        body["note"] = note
    return client.post(f"{API}/staff/tickets/{ticket}/inspect-return", json=body)


def test_ticket_list_and_status_filter(client, damage_ticket):
    listed = data(client.get(f"{API}/staff/tickets?status=needs_staff"))["tickets"]
    assert [(t["ticket_number"], t["customer"]["name"], t["order_number"]) for t in listed] == [
        ("T-0501", "Lina Haddad", "1101")
    ]
    assert data(client.get(f"{API}/staff/tickets?status=awaiting_return"))["tickets"] == []
    assert len(data(client.get(f"{API}/staff/tickets"))["tickets"]) == 1


def test_ticket_detail_has_what_staff_need(client, damage_ticket):
    detail = data(client.get(f"{API}/staff/tickets/{damage_ticket}"))
    assert detail["proposed_action"] == {"action": "refund", "amount": 220.0}
    assert detail["order"]["item"]["price_paid"] == 220.0 and detail["order"]["days_since_delivery"] == 2
    assert "prepaid label" in detail["draft_reply"] and "Sole torn on arrival." in detail["summary"]
    assert [m["role"] for m in detail["conversation"]] == ["customer", "assistant"]
    assert [e["event"] for e in detail["events"]] == ["created"]
    assert detail["refunds"] == [] and detail["returns"] == []


def test_no_ticket_is_ever_resolved_by_the_bot(client, db, return_ticket, damage_ticket):
    statuses = {t.ticket_number: t.status for t in db.scalars(select(Ticket))}
    assert statuses == {"T-0501": "needs_staff", "T-0502": "needs_staff"}
    assert data(client.get(f"{API}/staff/tickets?status=resolved_by_bot"))["tickets"] == []


@pytest.mark.parametrize("which", ["return", "damage"])
def test_approve_sends_a_label_and_pays_nothing_yet(client, db, return_ticket, damage_ticket, which):
    ticket, item_id, label = {
        "return": (return_ticket, "itm_17", "RL-1042-17"),
        "damage": (damage_ticket, "itm_21", "RL-1101-21"),
    }[which]
    approved = data(approve(client, ticket))
    assert (approved["status"], approved["resolved_by"], approved["resolved_at"]) == (
        "awaiting_return",
        "Asha",
        None,
    )
    assert approved["returns"] == [
        {"label_code": label, "status": "label_sent", "reason": approved["returns"][0]["reason"]}
    ]
    assert approved["refunds"] == [] and count(db, Refund) == 0
    assert [e["event"] for e in approved["events"]] == ["created", "approved", "label_sent", "reply_sent"]
    assert label in approved["final_reply"] and approved["final_reply"].startswith(approved["draft_reply"])
    assert db.get(OrderItem, item_id).return_status == "return_started"
    assert label in db.scalar(select(OutboundMessage)).body

    error(approve(client, ticket), 409, "TICKET_ALREADY_RESOLVED")
    listed = data(client.get(f"{API}/staff/tickets?status=awaiting_return"))["tickets"]
    assert [(t["ticket_number"], t["return_status"]) for t in listed] == [(ticket, "label_sent")]


def test_approve_with_an_edited_reply_logs_the_edit(client, damage_ticket):
    approved = data(approve(client, damage_ticket, final_reply="Approved, thank you for the photos."))
    assert approved["final_reply"].startswith("Approved, thank you for the photos.")
    assert "RL-1101-21" in approved["final_reply"]  # code always adds the label
    assert "reply_edited" in [e["event"] for e in approved["events"]]


def test_reject_at_review_records_the_note_and_sends_nothing_back(client, db, damage_ticket):
    body = {
        "staff_name": "Asha",
        "note": "Photos show wear, not transit damage.",
        "final_reply": "We can't approve this.",
    }
    rejected = data(client.post(f"{API}/staff/tickets/{damage_ticket}/reject", json=body))
    assert (rejected["status"], rejected["resolution_note"]) == ("rejected", body["note"])
    assert [e["event"] for e in rejected["events"]] == ["created", "rejected", "reply_sent"]
    assert (count(db, Refund), count(db, ReturnRecord)) == (0, 0)
    assert db.get(OrderItem, "itm_21").return_status == "none"
    assert db.scalar(select(OutboundMessage)).body == "We can't approve this."
    error(approve(client, damage_ticket), 409, "TICKET_ALREADY_RESOLVED")
    error(inspect(client, damage_ticket, "received_ok"), 409, "NOT_AWAITING_RETURN")


def test_approval_rechecks_the_rules(client, db, damage_ticket):
    ticket = db.scalar(select(Ticket))
    ticket.proposed_action = {"action": "refund", "amount": 999.0}  # tampered after creation
    db.commit()
    error(approve(client, damage_ticket), 409, "RULE_CHECK_FAILED")

    ticket.proposed_action = {"action": "refund", "amount": 220.0}
    db.get(OrderItem, "itm_21").return_status = "refunded"  # already refunded some other way
    db.commit()
    error(approve(client, damage_ticket), 409, "RULE_CHECK_FAILED")
    db.expire_all()
    assert db.scalar(select(Ticket)).status == "needs_staff"
    assert (count(db, Refund), count(db, ReturnRecord)) == (0, 0)


def test_money_cannot_be_paid_before_approval(client, db, return_ticket):
    error(inspect(client, return_ticket, "received_ok"), 409, "NOT_AWAITING_RETURN")
    assert count(db, Refund) == 0


@pytest.mark.parametrize(("which", "amount"), [("return", 129.0), ("damage", 220.0)])
def test_shoes_received_as_described_pays_the_refund_once(
    client, db, return_ticket, damage_ticket, which, amount
):
    ticket, item_id = {"return": (return_ticket, "itm_17"), "damage": (damage_ticket, "itm_21")}[which]
    approve(client, ticket)
    detail = data(inspect(client, ticket, "received_ok"))
    assert (detail["status"], detail["returns"][0]["status"]) == ("refunded", "received")
    assert [(r["amount"], r["approved_by"]) for r in detail["refunds"]] == [(amount, "Asha")]
    assert [e["event"] for e in detail["events"]][-3:] == ["return_inspected", "refund_issued", "reply_sent"]
    assert f"${amount:.2f}" in detail["final_reply"] and detail["resolved_at"]
    assert db.get(OrderItem, item_id).return_status == "refunded"
    assert count(db, OutboundMessage) == 2  # the label, then the refund confirmation

    error(inspect(client, ticket, "received_ok"), 409, "NOT_AWAITING_RETURN")
    assert count(db, Refund) == 1


def test_shoes_not_as_described_declines_and_blocks_a_second_return(client, db, return_ticket, scripted):
    approve(client, return_ticket)
    error(inspect(client, return_ticket, "received_not_ok"), 422, "VALIDATION_ERROR")  # a note is required
    detail = data(inspect(client, return_ticket, "received_not_ok", "Soles are scuffed from outdoor wear."))
    assert (detail["status"], detail["returns"][0]["status"]) == ("rejected", "declined")
    assert detail["refunds"] == [] and count(db, Refund) == 0
    assert (
        detail["resolution_note"] == "Soles are scuffed from outdoor wear."
        and "scuffed" in detail["final_reply"]
    )
    assert db.get(OrderItem, "itm_17").return_status == "return_declined"

    sid = session(client)
    script = [[call("start_return", order_number="1042", item_id="itm_17", reason="try again")],
              [respond("answered", "That item can't be returned again.")]]  # fmt: skip
    reply = chat(client, sid, "return 1042 again", scripted, script)
    run = data(client.get(f"{API}/runs/{reply['run_id']}"))
    step = next(s for s in run["steps"] if s["name"] == "start_return")
    assert step["error"] == "NOT_ELIGIBLE_FOR_RETURN" and "ALREADY_RETURNED" in step["output"]["hint"]


def test_shoes_never_received_closes_the_ticket_and_frees_the_item(client, db, return_ticket):
    approve(client, return_ticket)
    detail = data(inspect(client, return_ticket, "not_received"))
    assert (detail["status"], detail["returns"][0]["status"]) == ("closed", "not_received")
    assert count(db, Refund) == 0 and "no refund was paid" in detail["final_reply"]
    assert db.get(OrderItem, "itm_17").return_status == "none"


def test_escalation_ticket_is_approved_with_a_reply_and_has_nothing_to_inspect(client, db, scripted):
    sid = session(client, "cus_sofia")
    script = [[call("escalate_to_staff", category="other", order_number="1097",
                    summary="Order 1097 is marked lost by the carrier; customer wants it traced.")],
              [respond("ticket_created", "Passed to our team. Reference T-0501.")]]  # fmt: skip
    chat(client, sid, "my parcel is lost", scripted, script)
    approved = data(approve(client, "T-0501", final_reply="We have opened a trace with the carrier."))
    assert (approved["status"], approved["returns"], approved["refunds"]) == ("approved", [], [])
    assert [e["event"] for e in approved["events"]] == ["created", "reply_edited", "approved", "reply_sent"]
    assert approved["resolved_at"]
    error(inspect(client, "T-0501", "received_ok"), 409, "NOT_AWAITING_RETURN")


def test_a_stopped_run_leaves_a_ticket_staff_can_answer_and_close(client, db, scripted):
    sid = session(client)
    looping = [[call("get_order", order_number="1042")]]  # the same call again and again
    stopped = chat(client, sid, "where is order 1042?", scripted, looping)
    assert (stopped["exit_reason"], stopped["outcome"]) == ("loop_detected", "cannot_complete")
    assert stopped["ticket"] == {"ticket_number": "T-0501", "type": "system_failure", "status": "needs_staff"}
    assert "T-0501" in stopped["reply"]
    detail = data(client.get(f"{API}/staff/tickets/T-0501"))
    assert "loop_detected" in detail["summary"] and detail["proposed_action"] is None
    approved = data(approve(client, "T-0501", final_reply="Order 1042 was delivered on 24 November."))
    assert (approved["status"], approved["refunds"], approved["returns"]) == ("approved", [], [])
    email = db.scalars(select(OutboundMessage)).all()[-1]
    assert "delivered on 24 November" in email.body


def test_staff_errors(client):
    error(client.get(f"{API}/staff/tickets/T-9999"), 404, "TICKET_NOT_FOUND")
    error(approve(client, "T-9999"), 404, "TICKET_NOT_FOUND")
    error(inspect(client, "T-9999", "received_ok"), 404, "TICKET_NOT_FOUND")
    error(client.post(f"{API}/staff/tickets/T-9999/approve", json={}), 422, "VALIDATION_ERROR")
    error(
        client.post(f"{API}/staff/tickets/T-9999/reject", json={"staff_name": "Asha"}),
        422,
        "VALIDATION_ERROR",
    )
    bad = {"staff_name": "A", "result": "maybe"}
    error(client.post(f"{API}/staff/tickets/T-9999/inspect-return", json=bad), 422, "VALIDATION_ERROR")
