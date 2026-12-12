import base64
import hashlib
import json
import stat
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa

from garmin_train import chatgpt

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
AUTH = f"{ISSUER}/api/accounts/authorize"
TOKEN = f"{ISSUER}/api/accounts/oauth/token"
JWKS = f"{ISSUER}/.well-known/jwks.json"
MODELS = f"{RESOURCE}/models"
RESPONSES = f"{RESOURCE}/responses"
CLIENT = "oaiapp_test"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
SUMMARY = "Language: en\n1. Squat | sets: 3 | reps: 8–12 | weight: 52.5 kg | increase by 2.5 kg"


@pytest.fixture(scope="module")
def signing_keys():
    return tuple(rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


class OpenAIService:
    def __init__(self, keys, executor):
        self.keys, self.executor = keys, executor
        self.auth, self.calls = [], []
        self.exchange, self.callbacks, self.visits = deque(), deque(), []

    def request(self, session, method, url, **kwargs):
        assert not session.trust_env and not kwargs["allow_redirects"]
        assert self.exchange, f"Unexpected HTTP request {method} {url}"
        expected_method, expected_url, status, payload = self.exchange.popleft()
        assert (method, url) == (expected_method, expected_url)
        self.calls.append((method, url, kwargs))
        if callable(payload):
            payload = payload()
        response = requests.Response()
        response.status_code = status
        response._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        response._content_consumed = True
        return response

    def open(self, url):
        origin, query = url.split("?", 1)
        assert origin == AUTH
        params = {key: values[0] for key, values in parse_qs(query).items()}
        self.auth.append(params)
        assert self.callbacks, "Unexpected browser launch"
        callback = self.callbacks.popleft()
        redirect = urlsplit(params["redirect_uri"])
        assert (redirect.scheme, redirect.hostname, redirect.path) == ("http", "127.0.0.1", "/auth/callback")
        fields = {"state": params["state"], "code": "one-time-code", "scope": SCOPES}
        if params["client_id"] == "dynamic_agent_client":
            fields["client_id"] = CLIENT
        fields.update(callback)
        url = f'{params["redirect_uri"]}?{urlencode(fields, doseq=True)}'
        self.visits.append(self.executor.submit(self.visit, url))
        return True

    @staticmethod
    def visit(url):
        try:
            with build_opener(ProxyHandler({})).open(url, timeout=3) as response:
                return response.read()
        except HTTPError as error:
            return error.read()

    def jwks(self):
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.keys[0].public_key(), as_dict=True)
        self.exchange.append(("GET", JWKS, 200, {"keys": [jwk | {"kid": "key", "use": "sig", "alg": "RS256"}]}))

    def authorization(self, *, callback=None, scope=SCOPES, claims=None, wrong_signature=False):
        self.callbacks.append(callback or {})

        def payload():
            identity = {"iss": ISSUER, "aud": CLIENT, "exp": int(time.time()) + 300,
                        "sub": "user", "email": "user@example.invalid", "nonce": self.auth[-1]["nonce"]}
            signed = jwt.encode(identity | (claims or {}), self.keys[wrong_signature], "RS256", headers={"kid": "key"})
            return tokens() | {"id_token": signed, "scope": scope}

        self.exchange.append(("POST", TOKEN, 200, payload))
        self.jwks()

    def inference(self, payload, *, model_status=200):
        models = {"models": [{"slug": "hidden", "visibility": "hidden"},
                             {"slug": "gpt-6.2-sol", "visibility": "list"},
                             {"slug": "gpt-6.1-sol", "visibility": "list"}]}
        self.exchange.append(("GET", MODELS, model_status, models))
        if model_status == 200:
            self.exchange.append(("POST", RESPONSES, 200, payload))


@pytest.fixture
def openai(monkeypatch, signing_keys):
    with ThreadPoolExecutor(max_workers=1) as executor:
        service = OpenAIService(signing_keys, executor)
        monkeypatch.setattr(requests.Session, "request", lambda session, *args, **kw: service.request(session, *args, **kw))
        monkeypatch.setattr(chatgpt.webbrowser, "open", service.open)
        yield service
        for visit in service.visits:
            assert b"Return to garmin-train" in visit.result()
        assert not service.exchange


def tokens(access="first-access", refresh="first-refresh"):
    return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": 3600, "scope": SCOPES}


def state_path(root):
    return root / "chatgpt" / "state.json"


def state(root):
    return json.loads(state_path(root).read_bytes())


def expire(root):
    state_path(root).write_text(json.dumps(state(root) | {"expires_at": 0}))


def frame(kind, **fields):
    return b"data: " + json.dumps({"type": kind, **fields}).encode() + b"\n\n"


DELTA = frame("response.output_text.delta", delta="The prior performance supports this increase.")
COMPLETED = frame("response.completed")


def test_register_then_reauthorize_same_account(tmp_path, openai, capsys):
    openai.authorization()
    chatgpt.login(tmp_path)
    authorization = openai.auth[0]
    initial = state(tmp_path)
    assert initial["client_id"] == CLIENT and initial["subject"] == "user"
    assert stat.S_IMODE(state_path(tmp_path).stat().st_mode) == 0o600
    assert stat.S_IMODE(state_path(tmp_path).parent.stat().st_mode) == 0o700
    assert authorization["client_id"] == "dynamic_agent_client"
    assert authorization["agent_name_hint"] == "garmin-train"
    assert authorization["resource"] == RESOURCE
    assert set(authorization["scope"].split()) == set(SCOPES.split())
    assert authorization["response_type"] == "code"
    assert authorization["code_challenge_method"] == "S256"
    data = openai.calls[0][2]["data"]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).decode().rstrip("=")
    assert authorization["code_challenge"] == challenge
    assert data == {"client_id": CLIENT, "resource": RESOURCE, "grant_type": "authorization_code",
                    "code": "one-time-code", "redirect_uri": authorization["redirect_uri"],
                    "code_verifier": data["code_verifier"]}

    openai.authorization()
    chatgpt.login(tmp_path)
    returning = openai.auth[1]
    assert returning["ext_agent_host_id"] == authorization["ext_agent_host_id"] == initial["ext_agent_host_id"]
    assert returning["client_id"] == CLIENT and "agent_name_hint" not in returning and "prompt" not in returning
    assert returning["id_token_hint"] == initial["id_token"]
    for field in ("state", "nonce", "code_challenge"):
        assert returning[field] != authorization[field]
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""


@pytest.mark.parametrize(("callback", "message"), [
    ({"state": "not-our-state"}, "invalid sign-in callback"),
    ({"state": ["duplicate", "state"]}, "invalid sign-in callback"),
    ({"client_id": ""}, "invalid sign-in callback"),
    ({"client_id": "dynamic_agent_client"}, "invalid sign-in callback"),
    ({"error": "access_denied"}, "sign-in was declined"),
    ({"error": "access_denied", "state": "not-our-state"}, "invalid sign-in callback"),
])
def test_reject_callbacks_without_token_exchange(tmp_path, openai, callback, message):
    openai.callbacks.append(callback)
    with pytest.raises(ValueError, match=message):
        chatgpt.login(tmp_path)
    assert set(state(tmp_path)) == {"ext_agent_host_id"}


@pytest.mark.parametrize(("claims", "wrong_signature"), [
    ({"nonce": "foreign"}, False), ({"iss": "https://example.invalid"}, False), ({"aud": "other-client"}, False),
    ({"aud": [CLIENT, "other-client"]}, False), ({"exp": 1}, False), ({}, True),
])
def test_unverified_id_does_not_replace_credentials(tmp_path, openai, claims, wrong_signature):
    openai.authorization()
    chatgpt.login(tmp_path)
    before = state_path(tmp_path).read_bytes()
    openai.authorization(claims=claims, wrong_signature=wrong_signature)
    with pytest.raises(ValueError, match="identity could not be verified"):
        chatgpt.login(tmp_path)
    assert state_path(tmp_path).read_bytes() == before


def test_returning_client_and_account_cannot_be_swapped(tmp_path, openai):
    openai.authorization()
    chatgpt.login(tmp_path)
    before = state_path(tmp_path).read_bytes()
    openai.callbacks.append({"client_id": "oaiapp_another"})
    with pytest.raises(ValueError, match="invalid sign-in callback"):
        chatgpt.login(tmp_path)
    openai.authorization(claims={"sub": "another-user"})
    with pytest.raises(ValueError, match="did not match the saved registration"):
        chatgpt.login(tmp_path)
    assert state_path(tmp_path).read_bytes() == before


def test_invalid_code_restarts_with_issued_client(tmp_path, openai):
    openai.callbacks.append({})
    openai.exchange.append(("POST", TOKEN, 400, {"error": "invalid_grant"}))
    openai.authorization()
    chatgpt.login(tmp_path)
    assert [params["client_id"] for params in openai.auth] == ["dynamic_agent_client", CLIENT]
    assert openai.auth[0]["state"] != openai.auth[1]["state"]
    assert "agent_name_hint" not in openai.auth[1]


def test_grant_comes_from_token_exchange_and_can_be_enabled(tmp_path, openai):
    openai.authorization(scope="openid profile email")
    with pytest.raises(ValueError, match="plan usage was not granted"):
        chatgpt.login(tmp_path)
    registration = state(tmp_path)
    assert registration["subject"] == "user"
    assert registration["refresh_token"] is None
    with pytest.raises(ValueError, match="plan usage was not granted"):
        chatgpt.explain_plan(tmp_path, SUMMARY)
    openai.authorization()
    chatgpt.login(tmp_path)
    assert openai.auth[-1]["client_id"] == CLIENT and openai.auth[-1]["prompt"] == "consent"


def test_reset_allows_switch_from_ineligible_account(tmp_path, openai):
    openai.authorization(scope="openid profile email")
    with pytest.raises(ValueError, match="plan usage was not granted"):
        chatgpt.login(tmp_path)
    original = state(tmp_path)
    openai.authorization(claims={"sub": "eligible"})
    with pytest.raises(ValueError, match="did not match the saved registration") as error:
        chatgpt.login(tmp_path)
    assert str(state_path(tmp_path)) in str(error.value)
    assert state(tmp_path) == original

    state_path(tmp_path).unlink()
    openai.authorization(claims={"sub": "eligible"})
    chatgpt.login(tmp_path)
    assert openai.auth[-1]["client_id"] == "dynamic_agent_client"
    registration = state(tmp_path)
    assert registration["subject"] == "eligible"
    assert registration["ext_agent_host_id"] != original["ext_agent_host_id"]


def test_refresh_rotates_before_usage_and_sends_only_summary(tmp_path, openai):
    (tmp_path / "private-history").write_text("PRIVATE DO NOT SEND")
    openai.authorization()
    chatgpt.login(tmp_path)
    expire(tmp_path)

    def refreshed():
        with pytest.raises(ValueError, match="Another command is using the ChatGPT session"):
            chatgpt.login(tmp_path)
        return tokens("new-access", "new-refresh")

    openai.exchange.append(("POST", TOKEN, 200, refreshed))
    openai.inference(b": keep-alive\n\nevent: response.output_text.delta\n" + DELTA + COMPLETED)
    assert chatgpt.explain_plan(tmp_path, SUMMARY) == "The prior performance supports this increase."
    rotated = state(tmp_path)
    assert rotated["access_token"] == "new-access"
    assert rotated["refresh_token"] == "new-refresh"
    assert rotated["expires_at"] > time.time()
    assert (tmp_path / "private-history").read_text() == "PRIVATE DO NOT SEND"
    refresh, models, response = [call[2] for call in openai.calls[-3:]]
    assert refresh["data"] == {"grant_type": "refresh_token", "client_id": CLIENT, "resource": RESOURCE,
                               "refresh_token": "first-refresh"}
    assert models["headers"] == {"Authorization": "Bearer new-access"}
    assert response["headers"]["Authorization"] == "Bearer new-access"
    assert response["stream"] is True
    body = response["json"]
    assert set(body) == {"input", "instructions", "model", "store", "stream"}
    assert body["store"] is False and body["stream"] is True
    assert body["model"] == "gpt-6.2-sol"
    assert body["input"] == [{"role": "user", "content": SUMMARY}]
    assert "do not change" in body["instructions"]
    openai.inference(DELTA + COMPLETED)
    chatgpt.explain_plan(tmp_path, SUMMARY)


@pytest.mark.parametrize("subject", ["user", "other-user"])
def test_rotated_token_survives_signing_key_outage_without_unverified_inference(tmp_path, openai, subject):
    openai.authorization()
    chatgpt.login(tmp_path)
    expire(tmp_path)
    token = jwt.encode({"iss": ISSUER, "aud": CLIENT, "exp": int(time.time()) + 300, "sub": subject},
                       openai.keys[0], "RS256", headers={"kid": "key"})
    openai.exchange.append(("POST", TOKEN, 200, tokens("new-access", "new-refresh") | {"id_token": token}))
    openai.exchange.append(("GET", JWKS, 503, {}))

    with pytest.raises(ValueError, match="identity could not be verified"):
        chatgpt.explain_plan(tmp_path, SUMMARY)

    openai.jwks()
    if subject != "user":
        with pytest.raises(ValueError, match="identity could not be verified"):
            chatgpt.explain_plan(tmp_path, SUMMARY)
        return
    openai.inference(DELTA + COMPLETED)
    assert chatgpt.explain_plan(tmp_path, SUMMARY) == "The prior performance supports this increase."
    _, _, model_request = openai.calls[-2]
    assert model_request["headers"] == {"Authorization": "Bearer new-access"}
    assert state(tmp_path)["refresh_token"] == "new-refresh"


def test_refresh_with_narrowed_grant_does_not_infer(tmp_path, openai):
    openai.authorization()
    chatgpt.login(tmp_path)
    expire(tmp_path)
    subset = SCOPES.replace(" chatgpt.tokens.use.direct", "")
    openai.exchange.append(("POST", TOKEN, 200, tokens("new-access", "new-refresh") | {"scope": subset}))
    with pytest.raises(ValueError, match="plan usage was not granted"):
        chatgpt.explain_plan(tmp_path, SUMMARY)
    rotated = state(tmp_path)
    assert rotated["refresh_token"] == "new-refresh"
    assert rotated["scopes"] == subset.split()


@pytest.mark.parametrize("status", [400, 503])
def test_revoked_refresh_clears_secrets_but_temporary_failure_does_not(tmp_path, openai, status):
    openai.authorization()
    chatgpt.login(tmp_path)
    expire(tmp_path)
    before = state_path(tmp_path).read_bytes()
    payload = {"error": "refresh_token_reused", "error_description": "first-refresh"}
    openai.exchange.append(("POST", TOKEN, status, payload))
    with pytest.raises(ValueError, match="coach-login again" if status == 400 else "temporarily unavailable") as error:
        chatgpt.explain_plan(tmp_path, SUMMARY)
    assert "first-refresh" not in str(error.value)
    if status == 400:
        registration = state(tmp_path)
        assert registration["client_id"] == CLIENT
        assert registration["subject"] == "user"
        assert not {"access_token", "refresh_token", "id_token"} & registration.keys()
        with pytest.raises(ValueError, match="coach-login again"):
            chatgpt.explain_plan(tmp_path, SUMMARY)
    else:
        assert state_path(tmp_path).read_bytes() == before


@pytest.mark.parametrize(("tail", "message"), [
    (b"", "before providing a complete explanation"),
    (b"data: [DONE]\n\n", "before providing a complete explanation"),
    (COMPLETED.rstrip(b"\n"), "before providing a complete explanation"),
    (frame("response.incomplete"), "incomplete explanation"),
    (frame("response.failed", response={"error": {"code": "subscription_sharing_usage_limit_exceeded"}}), "usage limit"),
    (frame("error", code="subscription_sharing_usage_unavailable"), "temporarily unavailable"),
    (b"data: {\n\n", "before providing a complete explanation"),
])
def test_partial_streams_never_return_rationale(tmp_path, openai, tail, message):
    openai.authorization()
    chatgpt.login(tmp_path)
    openai.inference(DELTA + tail)
    with pytest.raises(ValueError, match=message) as error:
        chatgpt.explain_plan(tmp_path, SUMMARY)
    assert "prior performance" not in str(error.value)


def test_missing_auth_and_insecure_storage_do_not_infer(tmp_path, openai):
    with pytest.raises(ValueError, match="coach-login first"):
        chatgpt.explain_plan(tmp_path, SUMMARY)
    assert not (tmp_path / "chatgpt").exists()
    openai.authorization()
    chatgpt.login(tmp_path)
    original = state_path(tmp_path).read_bytes()
    state_path(tmp_path).chmod(0o644)
    with pytest.raises(ValueError, match="owner-only file and directory"):
        chatgpt.explain_plan(tmp_path, SUMMARY)
    assert state_path(tmp_path).read_bytes() == original


def test_api_auth_rejection_requires_sign_in(tmp_path, openai):
    openai.authorization()
    chatgpt.login(tmp_path)
    openai.inference(b"", model_status=401)
    with pytest.raises(ValueError, match="coach-login again"):
        chatgpt.explain_plan(tmp_path, SUMMARY)


def test_coach_chat_sends_ordered_roles_without_storing_conversation(tmp_path, openai):
    openai.authorization()
    chatgpt.login(tmp_path)
    openai.inference(DELTA + COMPLETED)
    history = (("user", "Что делать дальше?"), ("assistant", "Начните со спины."), ("user", "Какие веса?"))
    assert chatgpt.coach_reply(tmp_path, history, context='{"next_workout":null}') == (
        "The prior performance supports this increase."
    )
    body = openai.calls[-1][2]["json"]
    assert body["store"] is False
    assert "Do not invent history" in body["instructions"]
    assert body["input"][0]["content"].endswith('{"next_workout":null}')
    assert body["input"][1:] == [{"role": role, "content": message} for role, message in history]


def journal_call(call_id, arguments='{"date_from":null,"date_to":null,"limit":1,"offset":0}', name="read_workout_journal"):
    return {"type": "function_call", "name": name, "arguments": arguments, "call_id": call_id}


def test_coach_returns_only_the_requested_local_journal_page_to_chatgpt(tmp_path, openai):
    openai.authorization()
    chatgpt.login(tmp_path)
    reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "encrypted"}
    call = journal_call("call_1")
    openai.inference(frame("response.completed", response={"output": [reasoning, call]}))
    openai.exchange.append(("POST", RESPONSES, 200, DELTA + COMPLETED))

    page = {"workouts": [{"date": "2026-09-01", "sets": [{"exercise": "Присед", "reps": 8, "kg": 60}]}]}

    def journal_read(arguments):
        assert json.loads(arguments) == {"date_from": None, "date_to": None, "limit": 1, "offset": 0}
        return page

    messages = (("user", "Что было на последней тренировке?"),)
    assert chatgpt.coach_reply(tmp_path, messages, journal_read=journal_read) == (
        "The prior performance supports this increase."
    )
    first, second = (request[2]["json"] for request in openai.calls[-2:])
    assert first["input"] == [{"role": "user", "content": messages[0][1]}]
    assert [tool["name"] for tool in first["tools"]] == ["read_workout_journal"]
    assert first["include"] == ["reasoning.encrypted_content"]
    assert second["store"] is False and "previous_response_id" not in second
    assert second["input"][:-1] == [*first["input"], reasoning, call]
    result = second["input"][-1]
    assert result["type"] == "function_call_output" and result["call_id"] == "call_1"
    assert json.loads(result["output"]) == page


@pytest.mark.parametrize("permission", [False, True])
def test_coach_rejects_unavailable_tools_without_reading_journal(tmp_path, openai, permission):
    openai.authorization()
    chatgpt.login(tmp_path)
    call = journal_call("call_1", name="run_sql" if permission else "read_workout_journal")
    openai.inference(frame("response.completed", response={"output": [call]}))

    def journal_read(_):
        pytest.fail("Unexpected journal access")

    with pytest.raises(ValueError, match="before providing a complete explanation"):
        chatgpt.coach_reply(tmp_path, (("user", "Открой журнал"),), journal_read=journal_read if permission else None)
    assert ("tools" in openai.calls[-1][2]["json"]) is permission


def test_coach_bounds_journal_reads_and_still_allows_a_final_reply(tmp_path, openai):
    openai.authorization()
    chatgpt.login(tmp_path)

    def tool_response(offset):
        call = journal_call(f"call_{offset}", f'{{"offset":{offset}}}')
        return frame("response.completed", response={"output": [call]})

    openai.inference(tool_response(0))
    for offset in (1, 2):
        openai.exchange.append(("POST", RESPONSES, 200, tool_response(offset)))
    openai.exchange.append(("POST", RESPONSES, 200, DELTA + COMPLETED))
    reads = []

    def journal_read(arguments):
        reads.append(json.loads(arguments)["offset"])
        return {"workouts": [], "next_offset": len(reads)}

    assert chatgpt.coach_reply(tmp_path, (("user", "Что было в журнале?"),), journal_read=journal_read)
    assert reads == [0, 1, 2]
    assert openai.calls[-1][2]["json"]["tool_choice"] == "none"
