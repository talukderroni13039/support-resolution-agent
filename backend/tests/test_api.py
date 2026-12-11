"""API tests: the envelope on every endpoint, each Week 1 error code, and the chat flow end to end
with a scripted runner (no API calls)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.core.database import get_db
from src.core.dependencies import get_app_settings, get_clock, get_runner
from src.domains.agent.raw_loop_runner import RawLoopRunner
from src.domains.chat.standard_responses import OUT_OF_SCOPE_REFUSAL
from src.llm.budget_guard import LLMError
from src.main import app
from tests.fakes import ScriptedChatModel, call, respond

API = "/api/v1"


@pytest.fixture
def scripted() -> ScriptedChatModel:
    return ScriptedChatModel(
        [
            [call("get_order", order_number="1042")],
            [respond("answered", "Order 1042 was delivered on 24 November.")],
        ]
    )


@pytest.fixture
def client(engine, clock, settings, scripted) -> Iterator[TestClient]:
    def override_db() -> Iterator[Session]:
        with Session(engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_clock] = lambda: clock
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.dependency_overrides[get_runner] = lambda: RawLoopRunner(scripted)
    yield TestClient(app)  # not used as a context manager: the lifespan must not touch the real database
    app.dependency_overrides.clear()


def assert_ok(response, status: int = 200) -> dict:
    body = response.json()
    assert response.status_code == status, body
    assert body["success"] is True
    assert set(body) == {"success", "data", "meta"}
    assert body["meta"]["request_id"].startswith("req_")
    assert isinstance(body["meta"]["processing_time_ms"], int)
    return body["data"]


def assert_error(response, status: int, code: str) -> dict:
    body = response.json()
    assert response.status_code == status, body
    assert body["success"] is False
    assert set(body) == {"success", "error", "meta"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    assert body["meta"]["request_id"].startswith("req_")
    return body["error"]


def new_session(client: TestClient, customer_id: str = "cus_maya") -> str:
    return assert_ok(client.post(f"{API}/chat/sessions", json={"customer_id": customer_id}), 201)[
        "session_id"
    ]


def test_health(client):
    data = assert_ok(client.get(f"{API}/health"))
    assert data["database"] == {"status": "ok", "seeded": True, "customers": 8}
    assert data["model"]["api_key_configured"] is False  # test settings carry no key


def test_demo_customers(client):
    customers = assert_ok(client.get(f"{API}/demo/customers"))["customers"]
    assert len(customers) == 8
    assert {"id": "cus_maya", "name": "Maya Patel", "email": "maya@example.com"} in customers


def test_create_session(client):
    data = assert_ok(client.post(f"{API}/chat/sessions", json={"customer_id": "cus_maya"}), 201)
    assert data["session_id"].startswith("cnv_")
    assert data["customer"]["email"] == "maya@example.com"


def test_create_session_for_unknown_customer(client):
    assert_error(client.post(f"{API}/chat/sessions", json={"customer_id": "cus_nobody"}), 404, "NOT_FOUND")


def test_send_message_returns_the_spec_shape(client):
    session_id = new_session(client)
    data = assert_ok(
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "Has 1042 arrived?"})
    )
    assert set(data) == {
        "session_id", "run_id", "response_type", "outcome", "reply", "standalone_query", "intent",
        "pending_action", "ticket", "exit_reason", "usage", "validation", "timings", "trace",
    }  # fmt: skip
    assert (data["response_type"], data["outcome"], data["exit_reason"]) == (
        "answer",
        "answered",
        "completed",
    )
    assert data["reply"] == "Order 1042 was delivered on 24 November."
    assert data["usage"]["llm_calls"] == 2
    assert set(data["usage"]) == {
        "llm_calls", "agent_llm_calls", "input_tokens", "output_tokens", "cost_usd", "latency_ms",
    }  # fmt: skip
    assert {**data["validation"], "latency_ms": 0} == {
        "passed": True, "repaired": False, "issues": [], "latency_ms": 0,
    }  # fmt: skip
    assert set(data["timings"]) == {"analyze_ms", "act_ms", "validate_ms"}
    assert data["trace"] is None
    assert data["ticket"] is None and data["pending_action"] is None


def test_include_trace_returns_the_steps(client):
    session_id = new_session(client)
    data = assert_ok(
        client.post(
            f"{API}/chat/messages", json={"session_id": session_id, "message": "hi", "include_trace": True}
        )
    )
    assert [s["name"] for s in data["trace"] if s["type"] == "tool_call"] == ["get_order", "respond"]


def test_history_is_restored_and_run_trace_is_fetchable(client):
    session_id = new_session(client)
    sent = assert_ok(
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "Has 1042 arrived?"})
    )

    history = assert_ok(client.get(f"{API}/chat/sessions/{session_id}/messages"))
    assert history["customer"]["id"] == "cus_maya"
    assert [(m["role"], m["content"]) for m in history["messages"]] == [
        ("customer", "Has 1042 arrived?"),
        ("assistant", "Order 1042 was delivered on 24 November."),
    ]
    assert history["messages"][1]["run_id"] == sent["run_id"]
    assert history["messages"][1]["response_type"] == "answer"

    run = assert_ok(client.get(f"{API}/runs/{sent['run_id']}"))
    assert run["runner"] == "raw" and run["exit_reason"] == "completed"
    assert [s["step"] for s in run["steps"]] == [1, 2, 3, 4]
    assert run["steps"][1]["output"]["order_number"] == "1042"
    assert run["usage"]["llm_calls"] == 2


def test_second_message_sends_the_earlier_turns_to_the_agent(client, scripted):
    session_id = new_session(client)
    client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "Has 1042 arrived?"})
    client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "and when?"})
    last_request = scripted.requests[-1]["messages"]
    assert [m["content"] for m in last_request[:3]] == [
        "Has 1042 arrived?",
        "Order 1042 was delivered on 24 November.",
        "and when?",
    ]


def test_history_is_trimmed_to_the_configured_turns(client, scripted, settings):
    app.dependency_overrides[get_app_settings] = lambda: dataclasses.replace(settings, history_turns=1)
    scripted.script = [[respond("answered", "ok")]]
    session_id = new_session(client)
    for text in ("one", "two", "three"):
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": text})
    assert [m["content"] for m in scripted.requests[-1]["messages"]] == ["two", "ok", "three"]


def test_out_of_scope_is_a_200_refusal(client, scripted):
    scripted.script = [[respond("out_of_scope", "whatever the model wrote")]]
    session_id = new_session(client)
    data = assert_ok(
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "Capital of France?"})
    )
    assert (data["response_type"], data["outcome"], data["reply"]) == (
        "refusal",
        "out_of_scope",
        OUT_OF_SCOPE_REFUSAL,
    )


def test_clarification_and_not_found_are_200_with_a_typed_response(client, scripted):
    session_id = new_session(client)
    scripted.script = [[respond("needs_clarification", "Which order?")]]
    data = assert_ok(
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "refund please"})
    )
    assert data["response_type"] == "clarification"
    scripted.requests.clear()
    scripted.script = [[respond("not_found", "I couldn't find that order.")]]
    data = assert_ok(
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "order 9999"})
    )
    assert (data["response_type"], data["outcome"]) == ("answer", "not_found")


@pytest.mark.parametrize("message", ["", "   ", "x" * 2001])
def test_message_must_be_1_to_2000_characters(client, message):
    session_id = new_session(client)
    response = client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": message})
    assert_error(response, 422, "VALIDATION_ERROR")


def test_message_of_exactly_2000_characters_is_accepted(client, scripted):
    scripted.script = [[respond("answered", "ok")]]
    session_id = new_session(client)
    assert_ok(client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "x" * 2000}))


def test_missing_fields_are_a_validation_error(client):
    assert_error(client.post(f"{API}/chat/messages", json={"message": "hi"}), 422, "VALIDATION_ERROR")
    assert_error(client.post(f"{API}/chat/sessions", json={}), 422, "VALIDATION_ERROR")


def test_unknown_session(client):
    assert_error(
        client.post(f"{API}/chat/messages", json={"session_id": "cnv_missing", "message": "hi"}),
        404,
        "SESSION_NOT_FOUND",
    )
    assert_error(client.get(f"{API}/chat/sessions/cnv_missing/messages"), 404, "SESSION_NOT_FOUND")


def test_unknown_run_and_unknown_route_use_the_envelope(client):
    assert_error(client.get(f"{API}/runs/run_missing"), 404, "NOT_FOUND")
    assert_error(client.get(f"{API}/nope"), 404, "NOT_FOUND")


def test_model_timeout_is_a_504_and_the_trace_is_still_saved(client, scripted):
    scripted.script = [LLMError("LLM_TIMEOUT", "timed out")]
    session_id = new_session(client)
    assert_error(
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "hi"}),
        504,
        "LLM_TIMEOUT",
    )
    history = assert_ok(client.get(f"{API}/chat/sessions/{session_id}/messages"))
    assert [m["role"] for m in history["messages"]] == ["customer"]  # no invented assistant reply


def test_model_error_is_a_502(client, scripted):
    scripted.script = [LLMError("LLM_ERROR", "down")]
    session_id = new_session(client)
    assert_error(
        client.post(f"{API}/chat/messages", json={"session_id": session_id, "message": "hi"}),
        502,
        "LLM_ERROR",
    )


def test_reset_data_reseeds_in_dev(client):
    session_id = new_session(client)
    data = assert_ok(client.post(f"{API}/dev/reset-data"))
    assert data["seeded"]["orders"] == 25
    assert_error(client.get(f"{API}/chat/sessions/{session_id}/messages"), 404, "SESSION_NOT_FOUND")
    assert len(assert_ok(client.get(f"{API}/demo/customers"))["customers"]) == 8


def test_reset_data_is_blocked_outside_dev(client, settings):
    app.dependency_overrides[get_app_settings] = lambda: dataclasses.replace(settings, app_env="prod")
    assert_error(client.post(f"{API}/dev/reset-data"), 403, "FORBIDDEN")
    assert len(assert_ok(client.get(f"{API}/demo/customers"))["customers"]) == 8
