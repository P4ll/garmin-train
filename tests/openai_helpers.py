import json
import time
from collections import deque
from contextlib import closing
from copy import deepcopy
from http.client import HTTPConnection
from io import BytesIO
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
import requests

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
AUTH = f"{ISSUER}/api/accounts/authorize"
TOKEN = f"{ISSUER}/api/accounts/oauth/token"
JWKS = f"{ISSUER}/.well-known/jwks.json"
MODELS = f"{RESOURCE}/models"
RESPONSES = f"{RESOURCE}/responses"
CLIENT = "oaiapp_test"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


def tokens(access="first-access", refresh="first-refresh"):
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": SCOPES,
    }


def frame(kind, **fields):
    return b"data: " + json.dumps({"type": kind, **fields}).encode() + b"\n\n"


def journal_call(
    call_id, arguments='{"date_from":null,"date_to":null,"limit":1,"offset":0}', name="read_workout_journal"
):
    return {"type": "function_call", "name": name, "arguments": arguments, "call_id": call_id}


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
        # Later tool rounds can mutate the request body after it was sent.
        self.calls.append(deepcopy(kwargs))
        if callable(payload):
            payload = payload()
        response = requests.Response()
        response.status_code = status
        response.raw = BytesIO(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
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
        fields.update(callback(fields) if callable(callback) else callback)
        url = f"{params['redirect_uri']}?{urlencode(fields, doseq=True)}"
        self.visits.append(self.executor.submit(self.visit, url))
        return True

    @staticmethod
    def visit(url):
        target = urlsplit(url)
        assert target.port
        # Exercise the real callback without using proxies or following redirects.
        with closing(HTTPConnection("127.0.0.1", target.port, timeout=3)) as browser:
            browser.request("GET", f"{target.path}?{target.query}")
            with browser.getresponse() as response:
                assert response.status in (200, 400)
                assert response.headers["Cache-Control"] == "no-store"
                assert response.headers["Referrer-Policy"] == "no-referrer"
                body = response.read()
                assert b"one-time-code" not in body
                return body

    def jwks(self):
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.keys[0].public_key(), as_dict=True)
        self.exchange.append(("GET", JWKS, 200, {"keys": [jwk | {"kid": "key", "use": "sig", "alg": "RS256"}]}))

    def authorization(self, *, scope=SCOPES, claims=None, wrong_signature=False):
        self.callbacks.append({})

        def payload():
            identity = {
                "iss": ISSUER,
                "aud": CLIENT,
                "exp": int(time.time()) + 300,
                "sub": "user",
                "email": "user@example.invalid",
                "nonce": self.auth[-1]["nonce"],
            }
            signed = jwt.encode(
                identity | (claims or {}), self.keys[wrong_signature], "RS256", headers={"kid": "key"}
            )
            return tokens() | {"id_token": signed, "scope": scope}

        self.exchange.append(("POST", TOKEN, 200, payload))
        self.jwks()

    def inference(self, payload, *, model_status=200):
        models = {
            "models": [
                {"slug": "hidden", "visibility": "hidden"},
                {"slug": "gpt-6.2-sol", "visibility": "list"},
                {"slug": "gpt-6.1-sol", "visibility": "list"},
            ]
        }
        self.exchange.append(("GET", MODELS, model_status, models))
        if model_status == 200:
            self.exchange.append(("POST", RESPONSES, 200, payload))

    def reply(self, text, *, read_journal=False):
        answer = frame("response.output_text.delta", delta=text) + frame("response.completed")
        if not read_journal:
            self.inference(answer)
            return
        self.inference(frame("response.completed", response={"output": [journal_call("latest")]}))
        self.exchange.append(("POST", RESPONSES, 200, answer))
