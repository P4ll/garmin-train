import json
from datetime import date
from functools import partial
from traceback import format_exception

import pytest
from openai_helpers import MODELS, RESPONSES, TOKEN, frame, journal_call, tokens

from garmin_train.errors import AuthenticationError, StorageError, UpstreamError
from garmin_train.repository import chatgpt
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.chat import read_chat_journal

PRIVATE = "private-response-value"
DELTA = frame("response.output_text.delta", delta=PRIVATE)
COMPLETED = frame("response.completed")
BAD_STREAM = "before providing a complete explanation"


@pytest.mark.parametrize("catalog", [
    pytest.param(b"{", id="malformed-json"),
    pytest.param([PRIVATE], id="not-an-object"),
    pytest.param({"models": {"slug": PRIVATE, "visibility": "list"}}, id="not-a-list"),
    pytest.param({"models": [{"visibility": "list", "slug": 123}]}, id="numeric-slug"),
])
def test_invalid_model_listing_does_not_start_inference(tmp_path, signed_in, catalog):
    signed_in.exchange.append(("GET", MODELS, 200, catalog))
    with pytest.raises(UpstreamError, match="No models are available") as caught:
        chatgpt.explain_plan(tmp_path, "Plan")
    assert PRIVATE not in "".join(format_exception(caught.value))


def test_model_listing_skips_invalid_entries_before_valid_model(tmp_path, signed_in):
    models = [None, {"visibility": "list", "slug": False}, {"visibility": "list", "slug": "visible"}]
    signed_in.exchange.extend([("GET", MODELS, 200, {"models": models}), ("POST", RESPONSES, 200, DELTA + COMPLETED)])
    assert chatgpt.explain_plan(tmp_path, "Plan") == PRIVATE
    assert signed_in.calls[-1]["json"]["model"] == "visible"


@pytest.mark.parametrize("bad_frame", [
    pytest.param(b'data: ["not-an-object"]\n\n', id="not-an-object"),
    pytest.param(frame(1, details=PRIVATE), id="numeric-event-type"),
    pytest.param(frame("response.output_text.delta", delta={"text": PRIVATE}), id="object-delta"),
    pytest.param(frame("response.completed", response=None), id="null-response"),
    pytest.param(frame("response.completed", response={"output": {"text": PRIVATE}}), id="object-output"),
    pytest.param(frame("response.completed", response={"output": [PRIVATE]}), id="invalid-output-item"),
])
def test_invalid_frame_never_returns_partial_text(tmp_path, signed_in, bad_frame):
    signed_in.inference(DELTA + bad_frame + COMPLETED)
    with pytest.raises(UpstreamError, match=BAD_STREAM) as caught:
        chatgpt.explain_plan(tmp_path, "Plan")
    assert PRIVATE not in "".join(format_exception(caught.value))


@pytest.mark.parametrize("fields", [
    pytest.param({"call_id": ""}, id="empty-call-id"),
    pytest.param({"call_id": 123}, id="numeric-call-id"),
    pytest.param({"arguments": {"private": PRIVATE}}, id="object-arguments"),
])
def test_invalid_tool_call_cannot_access_journal(tmp_path, signed_in, fields):
    call = journal_call("call_1") | fields
    signed_in.inference(frame("response.completed", response={"output": [call]}))

    def journal_read(_):
        pytest.fail("Malformed tool call read the journal")

    with pytest.raises(UpstreamError, match=BAD_STREAM) as caught:
        chatgpt.coach_reply(tmp_path, (("user", "Open journal"),), journal_read=journal_read)
    assert PRIVATE not in "".join(format_exception(caught.value))


def test_unknown_protocol_fields_survive_tool_replay(tmp_path, signed_in):
    output = [
        {"type": "future_item", "new_shape": {"value": [None, PRIVATE]}},
        journal_call("call_1") | {"unknown_metadata": {"k": True}},
    ]
    signed_in.inference(frame("response.completed", response={"output": output}))
    signed_in.exchange.append(("POST", RESPONSES, 200, frame("response.new_event") + DELTA + COMPLETED))

    assert chatgpt.coach_reply(tmp_path, (("user", "Open journal"),), journal_read=lambda _: {}) == PRIVATE
    assert signed_in.calls[-1]["json"]["input"][1:-1] == output


def test_journal_argument_numbers_are_not_coerced(tmp_path, signed_in):
    arguments = json.dumps({"date_from": None, "date_to": None, "limit": "1", "offset": 0})
    signed_in.inference(frame("response.completed", response={"output": [journal_call("call_1", arguments)]}))
    signed_in.exchange.append(("POST", RESPONSES, 200, DELTA + COMPLETED))
    read = partial(read_chat_journal, Journal(tmp_path), date(2026, 12, 1))

    assert chatgpt.coach_reply(tmp_path, (("user", "Open journal"),), journal_read=read) == PRIVATE
    tool_output = json.loads(signed_in.calls[-1]["json"]["input"][-1]["output"])
    assert set(tool_output) == {"error"}
    assert "limit (1–6)" in tool_output["error"]


@pytest.fixture
def expired_registration(tmp_path, signed_in):
    path = tmp_path / "chatgpt" / "state.json"
    path.write_text(json.dumps(json.loads(path.read_bytes()) | {"expires_at": 0}))
    return path


@pytest.mark.parametrize("fields", [
    pytest.param({"expires_in": True}, id="boolean-duration"),
    pytest.param({"expires_in": "3600"}, id="string-duration"),
    pytest.param({"expires_in": 10**400}, id="overflow-duration"),
    pytest.param({"scope": [PRIVATE]}, id="list-scope"),
    pytest.param({"refresh_token": {"secret": PRIVATE}}, id="object-refresh-token"),
])
def test_invalid_refresh_response_preserves_credentials(tmp_path, signed_in, expired_registration, fields):
    before = expired_registration.read_bytes()
    signed_in.exchange.append(("POST", TOKEN, 200, tokens(PRIVATE) | fields))
    with pytest.raises(UpstreamError, match="invalid token response") as caught:
        chatgpt.explain_plan(tmp_path, "Plan")
    assert expired_registration.read_bytes() == before
    assert PRIVATE not in "".join(format_exception(caught.value))


def test_invalid_refresh_identity_keeps_rotated_credentials(tmp_path, signed_in, expired_registration):
    signed_in.exchange.append(("POST", TOKEN, 200, tokens("new-access", "new-refresh") | {"id_token": None}))
    for _ in range(2):
        with pytest.raises(AuthenticationError, match="identity could not be verified"):
            chatgpt.explain_plan(tmp_path, "Plan")
    saved = json.loads(expired_registration.read_bytes())
    assert saved["refresh_token"] == "new-refresh"
    assert saved["pending_id_token"] is None


def test_invalid_saved_registration_is_rejected(tmp_path, signed_in):
    path = tmp_path / "chatgpt" / "state.json"
    path.write_text(json.dumps(json.loads(path.read_bytes()) | {"scopes": [PRIVATE, 123]}))
    with pytest.raises(StorageError, match="credential file is invalid") as caught:
        chatgpt.explain_plan(tmp_path, "Plan")
    assert PRIVATE not in "".join(format_exception(caught.value))
