import base64
import hashlib
import json
import os
import re
import secrets
import stat
import time
import uuid
import webbrowser
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socket import socket
from typing import (
    TYPE_CHECKING,
    Annotated,
    Literal,
    Never,
    NotRequired,
    TypedDict,
    Unpack,
    cast,
)
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
import requests
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from garmin_train.errors import AuthenticationError, StorageError, UpstreamError
from garmin_train.i18n import terminal_text
from garmin_train.repository.constants import chatgpt as config
from garmin_train.repository.filesystem.files import file_lock, write_json

if TYPE_CHECKING:
    from requests._types import JsonType


def _private(path: Path, *, directory: bool = False) -> None:
    entry = path.lstat()
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(entry.st_mode) or entry.st_uid != os.getuid() or entry.st_mode & 0o077:  # type: ignore[attr-defined]
        raise StorageError("ChatGPT credentials must be in an owner-only file and directory.")


@contextmanager
def _state_file(root: Path, *, create: bool = False) -> Iterator[Path]:
    if not hasattr(os, "getuid"):
        raise StorageError("This platform does not support the ChatGPT credential store.")
    directory = root / "chatgpt"
    try:
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            _private(directory, directory=True)
        except FileNotFoundError:
            raise AuthenticationError(config.NO_AUTH) from None
        with file_lock(directory / ".lock", "Another command is using the ChatGPT session. Try again when it finishes."):
            yield directory / "state.json"
    except OSError as exc:
        raise StorageError("Could not access the local ChatGPT credentials.") from exc


def _client_id(value: object) -> bool:
    return isinstance(value, str) and value != config.DYNAMIC_CLIENT and re.fullmatch(r"[\w.~-]{1,256}", value, re.ASCII) is not None


class _Credentials(TypedDict, total=False):
    access_token: str
    refresh_token: str | None
    scopes: list[str]
    expires_at: float
    earliest_refresh_at: int


class _State(_Credentials, total=False):
    ext_agent_host_id: str
    client_id: str
    issuer: object
    subject: object
    email: object
    id_token: object
    pending_id_token: object
    nonce: str


class _BoundaryModel(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)


class _Registration(_BoundaryModel):
    ext_agent_host_id: str
    client_id: str | None = None
    subject: object = None
    scopes: list[str] = Field(default_factory=list)


def _read_state(path: Path) -> _State:
    try:
        _private(path)
        state: object = json.loads(path.read_bytes())
        registration = _Registration.model_validate(state)
    except FileNotFoundError:
        return {}
    except ValueError:
        pass
    else:
        if "client_id" not in registration.model_fields_set or (
            _client_id(registration.client_id) and registration.subject
        ):
            return cast("_State", state)
    raise StorageError("The local ChatGPT credential file is invalid.")


def connected(root: Path) -> bool:
    path = root / "chatgpt" / "state.json"
    try:
        return path.is_file() and bool(_read_state(path).get("client_id"))
    except (OSError, StorageError):
        return False


def _session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False  # Do not send credentials through environment proxies or use netrc credentials.
    return session


class _ResponseBody(TypedDict):
    model: str
    instructions: str
    input: list[dict[str, object]]
    store: bool
    stream: bool
    tools: NotRequired[list[object]]
    parallel_tool_calls: NotRequired[bool]
    include: NotRequired[list[str]]
    tool_choice: NotRequired[str]


class _RequestOptions(TypedDict, total=False):
    data: dict[str, str | None]
    headers: dict[str, str]
    json: "JsonType"
    stream: bool


@contextmanager
def _request(
    session: requests.Session, method: str, url: str, **kwargs: Unpack[_RequestOptions],
) -> Iterator[requests.Response]:
    try:
        with session.request(method, url, allow_redirects=False, timeout=(10, 90), **kwargs) as response:
            yield response
    except requests.RequestException as exc:
        raise UpstreamError("Could not complete the connection to ChatGPT. Try again later.") from exc


def _object(response: requests.Response) -> dict[str, object]:
    try:
        value: object = response.json()
    except ValueError:
        return {}
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _same_secret(expected: str, actual: object) -> bool:
    return isinstance(actual, str) and secrets.compare_digest(expected.encode(), actual.encode())


def _callback(query: str, state: str, client: str) -> tuple[str, str]:
    try:
        fields = parse_qs(query, keep_blank_values=True, max_num_fields=32)
    except ValueError:
        raise AuthenticationError(config.BAD_CALLBACK) from None
    for name in ("state", "error", "code", "client_id"):
        if len(fields.get(name, [])) > 1:
            raise AuthenticationError(config.BAD_CALLBACK)
    states = fields.get("state")
    if not _same_secret(state, states[0] if states else None):
        raise AuthenticationError(config.BAD_CALLBACK)
    if "error" in fields:
        if fields["error"] == ["access_denied"]:
            raise AuthenticationError("ChatGPT sign-in was declined. No credentials were changed.")
        raise AuthenticationError("ChatGPT sign-in was not completed.")
    code = fields.get("code", [""])[0]
    issued = fields.get("client_id", [client])[0]
    if not code or not _client_id(issued) or (client != config.DYNAMIC_CLIENT and issued != client):
        raise AuthenticationError(config.BAD_CALLBACK)
    return code, issued


class _CallbackServer(HTTPServer):
    def __init__(self, state: str, client: str) -> None:
        self.state = state
        self.client = client
        self.result: tuple[str, str] | AuthenticationError | None = None
        super().__init__(("127.0.0.1", 0), _CallbackHandler)

    def handle_error(self, _request: socket | tuple[bytes, socket], _address: tuple[str, int]) -> None:
        # Avoid printing browser request diagnostics.
        pass

    def wait_for_grant(self) -> tuple[str, str]:
        deadline = time.monotonic() + 180
        while self.result is None and (remaining := deadline - time.monotonic()) > 0:
            self.timeout = remaining
            self.handle_request()
        if self.result is None:
            raise AuthenticationError("ChatGPT sign-in timed out. Run coach-login to try again.")
        if isinstance(self.result, AuthenticationError):
            raise self.result
        return self.result


class _CallbackHandler(BaseHTTPRequestHandler):
    server: _CallbackServer

    def setup(self) -> None:
        self.request.settimeout(2)
        super().setup()

    def log_message(self, format: str, /, *_args: object) -> None:
        # The callback URL contains the temporary authorization code.
        pass

    def do_GET(self) -> None:
        target = urlsplit(self.path)
        if (self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]
                or target.scheme or target.netloc or target.path != config.CALLBACK):
            self.send_error(404)
            return
        try:
            self.server.result = _callback(target.query, self.server.state, self.server.client)
        except AuthenticationError as exc:
            self.server.result = exc
        self.send_response(400 if isinstance(self.server.result, AuthenticationError) else 200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(b"Return to garmin-train to see the sign-in result.")


def _browser_grant(record: _State, client: str) -> tuple[str, str, str, str, str]:
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    with _CallbackServer(state, client) as server:
        redirect = f"http://127.0.0.1:{server.server_port}{config.CALLBACK}"
        params: dict[str, object] = {
            "client_id": client, "ext_agent_host_id": record["ext_agent_host_id"],
            "response_type": "code", "redirect_uri": redirect, "scope": config.SCOPES, "resource": config.RESOURCE,
            "state": state, "nonce": nonce, "code_challenge_method": "S256", "code_challenge": challenge,
        }
        if client == config.DYNAMIC_CLIENT:
            params["agent_name_hint"] = "garmin-train"
        elif record.get("client_id") == client:
            if record.get("id_token"):
                params["id_token_hint"] = record["id_token"]
            if "scopes" in record and not config.PLAN_SCOPES.issubset(record["scopes"]):
                params["prompt"] = "consent"
        try:
            opened = webbrowser.open(f"{config.AUTHORIZE}?{urlencode(params)}")
        except (webbrowser.Error, OSError):
            opened = False
        if not opened:
            raise AuthenticationError("Could not open a browser for ChatGPT sign-in.")
        code, issued = server.wait_for_grant()
    return code, issued, redirect, verifier, nonce


def _token_request(session: requests.Session, client: str, **form: str | None) -> tuple[int, dict[str, object]]:
    with _request(session, "POST", config.TOKEN, data={"client_id": client, "resource": config.RESOURCE, **form}) as response:
        return response.status_code, _object(response)


def _verify_id(
    session: requests.Session, raw_token: object, client: str, nonce: str, *, refresh: bool = False,
) -> dict[str, object]:
    if not isinstance(raw_token, str) or not raw_token:
        raise AuthenticationError(config.BAD_ID)
    try:
        header: dict[str, object] = jwt.get_unverified_header(raw_token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
            raise ValueError
        with _request(session, "GET", config.JWKS) as response:
            if response.status_code != 200:
                raise UpstreamError(config.BAD_ID)
            keys = _object(response).get("keys")
        if not isinstance(keys, list):
            raise ValueError
        [key] = [value for value in cast("list[object]", keys) if isinstance(value, dict) and value.get("kid") == kid]
        if key.get("kty") != "RSA" or key.get("use", "sig") != "sig" or key.get("alg", "RS256") != "RS256":
            raise ValueError
        claims: dict[str, object] = jwt.decode(
            raw_token, jwt.PyJWK.from_dict(key, algorithm="RS256"), algorithms=["RS256"],
            audience=client, issuer=config.ISSUER, options={"require": ["iss", "aud", "exp", "sub"]},
        )
        aud = claims["aud"]
        if (not claims["sub"] or ("azp" in claims or isinstance(aud, list) and len(aud) > 1)
                and claims.get("azp") != client):
            raise ValueError
        if (not refresh or "nonce" in claims) and not _same_secret(nonce, claims.get("nonce")):
            raise ValueError
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, OverflowError):
        raise AuthenticationError(config.BAD_ID) from None
    return claims


_NonEmptyText = Annotated[str, Field(min_length=1)]
_REFRESH_TOKEN: TypeAdapter[str] = TypeAdapter(_NonEmptyText)


class _TokenFields(_BoundaryModel):
    scope: str
    access_token: str
    token_type: str
    expires_in: int = Field(gt=0)


def _credentials(payload: dict[str, object]) -> _Credentials:
    try:
        fields = _TokenFields.model_validate(payload)
        scopes = fields.scope.split()
        refresh = (
            _REFRESH_TOKEN.validate_python(payload.get("refresh_token"), strict=True)
            if "offline_access" in scopes else None
        )
        expires_at = time.time() + fields.expires_in
    except (ValidationError, OverflowError):
        pass
    else:
        if re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", fields.access_token) and fields.token_type.lower() == "bearer":
            earliest = payload.get("earliest_refresh_at")
            return {
                "access_token": fields.access_token, "refresh_token": refresh,
                "scopes": scopes, "expires_at": expires_at,
                "earliest_refresh_at": earliest if type(earliest) is int else 0,
            }
    raise UpstreamError(config.BAD_TOKENS)


def _token_error(status: int, code: object) -> Never:
    if status == 429:
        raise UpstreamError(config.USAGE_LIMIT)
    if status >= 500:
        raise UpstreamError(config.UNAVAILABLE)
    if code == "invalid_client":
        raise AuthenticationError("OpenAI rejected the registered ChatGPT client.")
    raise AuthenticationError("ChatGPT token exchange failed (HTTP {status}). Run coach-login to try again.", status=status)


def login(root: Path) -> None:
    """Authorize this local installation in the system browser."""
    with _state_file(root, create=True) as path, _session() as session:
        previous = _read_state(path)
        if not previous:
            previous = {"ext_agent_host_id": uuid.uuid4().urn}
            write_json(path, previous)
        client = previous.get("client_id", config.DYNAMIC_CLIENT)
        for attempt in range(2):
            code, client, redirect, verifier, nonce = _browser_grant(previous, client)
            status, payload = _token_request(session, client, grant_type="authorization_code", code=code,
                                             code_verifier=verifier, redirect_uri=redirect)
            if status == 200:
                break
            if status != 400 or payload.get("error") != "invalid_grant" or attempt:
                _token_error(status, payload.get("error"))
        claims = _verify_id(session, payload.get("id_token"), client, nonce)
        if previous.get("subject", claims["sub"]) != claims["sub"]:
            raise AuthenticationError(
                "The ChatGPT account did not match the saved registration. To switch accounts, close all coach "
                "commands, remove only {path}, then run coach-login.",
                path=terminal_text(path.absolute()),
            )
        record: _State = {
            "ext_agent_host_id": previous["ext_agent_host_id"], "client_id": client,
            "issuer": claims["iss"], "subject": claims["sub"], "email": claims.get("email"),
            "id_token": payload["id_token"], "nonce": nonce, **_credentials(payload),
        }
        write_json(path, record)
        if not config.PLAN_SCOPES.issubset(record["scopes"]):
            raise AuthenticationError(config.NO_GRANT)


def _confirm_refresh(session: requests.Session, path: Path, record: _State) -> None:
    token = record["pending_id_token"]
    claims = _verify_id(session, token, record["client_id"], record["nonce"], refresh=True)
    if claims["sub"] != record["subject"]:
        raise AuthenticationError(config.BAD_ID)
    record["id_token"] = record.pop("pending_id_token")
    write_json(path, record)


def _access_token(session: requests.Session, path: Path, record: _State) -> str:
    if not record.get("client_id"):
        raise AuthenticationError(config.NO_AUTH)
    if not record.get("access_token"):
        raise AuthenticationError(config.REAUTH)
    if "pending_id_token" in record:
        _confirm_refresh(session, path, record)
    if not config.PLAN_SCOPES.issubset(record.get("scopes", [])):
        raise AuthenticationError(config.NO_GRANT)
    now = time.time()
    expiry = record["expires_at"]
    if now < expiry and (now + 60 < expiry or now < record.get("earliest_refresh_at", 0)):
        return record["access_token"]
    status, payload = _token_request(session, record["client_id"], grant_type="refresh_token",
                                     refresh_token=record["refresh_token"])
    if status != 200:
        code = payload.get("error")
        if status in (400, 401) and isinstance(code, str) and code in config.REVOKED:
            write_json(path, {key: record[key] for key in ("ext_agent_host_id", "client_id", "issuer", "subject", "email")})
            raise AuthenticationError(config.REAUTH)
        _token_error(status, code)
    record.update(_credentials(payload))
    if "id_token" in payload:
        # The server already rotated the refresh token. Save it before fetching signing keys.
        record["pending_id_token"] = payload["id_token"]
    write_json(path, record)
    if "pending_id_token" in record:
        _confirm_refresh(session, path, record)
    if not config.PLAN_SCOPES.issubset(record["scopes"]):
        raise AuthenticationError(config.NO_GRANT)
    return record["access_token"]


def _api_error(status: int | None = None, error: object = None) -> Never:
    code: object = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and code in config.INFERENCE_ERRORS:
        message = config.INFERENCE_ERRORS[code]
        if message in (config.REAUTH, config.NO_GRANT):
            raise AuthenticationError(message)
        raise UpstreamError(message)
    if status == 401:
        raise AuthenticationError(config.REAUTH)
    if status == 403:
        raise AuthenticationError("ChatGPT plan usage is not allowed for this request.")
    if status == 429:
        raise UpstreamError(config.USAGE_LIMIT)
    if status == 503:
        raise UpstreamError(config.UNAVAILABLE)
    if status is not None:
        raise UpstreamError("The ChatGPT request failed (HTTP {status}).", status=status)
    raise UpstreamError("ChatGPT could not generate an explanation.")


class _StreamFrame(_BoundaryModel):
    type: str
    delta: object = None
    response: object = None
    error: object = None
    code: object = None


class _CompletedResponse(_BoundaryModel):
    # The next inference turn replays output items with their unknown fields intact.
    output: list[dict[str, object]] = Field(default_factory=list)


_TEXT: TypeAdapter[str] = TypeAdapter(str)


def _stream_events(lines: Iterable[bytes]) -> Iterator[_StreamFrame]:
    data: list[bytes] = []
    for line in lines:
        if line.startswith(b"data:"):
            data.append(line[5:].removeprefix(b" "))
        if line or not data:
            continue
        frame = b"\n".join(data)
        data.clear()
        if frame == b"[DONE]":
            return
        yield _StreamFrame.model_validate_json(frame)


def _stream_result(lines: Iterable[bytes]) -> tuple[str, list[dict[str, object]]]:
    text: list[str] = []
    try:
        for event in _stream_events(lines):
            if event.type == "response.output_text.delta":
                text.append(_TEXT.validate_python(event.delta, strict=True))
            elif event.type == "response.completed":
                output = (
                    _CompletedResponse.model_validate(event.response).output
                    if "response" in event.model_fields_set else []
                )
                return "".join(text).strip(), output
            elif event.type in ("response.failed", "error"):
                error = event.error if "error" in event.model_fields_set else {"code": event.code}
                _api_error(error=event.response.get("error") if isinstance(event.response, dict) else error)
            elif event.type == "response.incomplete":
                raise UpstreamError("ChatGPT returned an incomplete explanation.")
    except ValidationError:
        pass
    raise UpstreamError(config.BAD_STREAM)


def explain_plan(root: Path, summary: str) -> str:
    """Send only the caller-selected plan summary; do not change its targets."""
    return _respond(root, config.INSTRUCTIONS, [{"role": "user", "content": summary}])


def coach_reply(
    root: Path, messages: tuple[tuple[str, str], ...], *, context: str = "",
    journal_read: Callable[[str], dict[str, object]] | None = None,
) -> str:
    inputs: list[dict[str, object]] = (
        [{"role": "user", "content": f"Локальный план (справка, не вопрос):\n{context}"}] if context else []
    )
    inputs.extend({"role": role, "content": text} for role, text in messages)
    return _respond(root, config.CHAT_INSTRUCTIONS, inputs, journal_read=journal_read)


class _ModelCatalog(_BoundaryModel):
    models: list[object]


class _ListedModel(_BoundaryModel):
    visibility: Literal["list"]
    slug: _NonEmptyText


def _select_model(session: requests.Session, headers: dict[str, str]) -> str:
    with _request(session, "GET", f"{config.RESOURCE}/models", headers=headers) as response:
        catalog = _object(response)
        if response.status_code != 200:
            _api_error(response.status_code, catalog.get("error"))
    try:
        models = _ModelCatalog.model_validate(catalog).models
    except ValidationError:
        models = []
    for item in models:
        try:
            return _ListedModel.model_validate(item).slug
        except ValidationError:
            continue
    raise UpstreamError("No models are available for this ChatGPT account.")


def _response_turn(
    session: requests.Session, headers: dict[str, str], body: _ResponseBody,
) -> tuple[str, list[dict[str, object]]]:
    with _request(session, "POST", f"{config.RESOURCE}/responses",
                  json=cast("JsonType", body), stream=True, headers=headers) as response:
        if response.status_code != 200:
            _api_error(response.status_code, _object(response).get("error"))
        return _stream_result(cast("Iterator[bytes]", response.iter_lines()))


class _JournalCall(_BoundaryModel):
    name: str
    arguments: str
    call_id: _NonEmptyText


def _journal_result(call: dict[str, object], journal_read: Callable[[str], dict[str, object]]) -> dict[str, object]:
    try:
        fields = _JournalCall.model_validate(call)
    except ValidationError:
        pass
    else:
        if fields.name == config.JOURNAL_TOOL["name"]:
            return {
                "type": "function_call_output", "call_id": fields.call_id,
                "output": json.dumps(journal_read(fields.arguments), ensure_ascii=False),
            }
    raise UpstreamError(config.BAD_STREAM)


def _respond(
    root: Path, instructions: str, inputs: list[dict[str, object]], *,
    journal_read: Callable[[str], dict[str, object]] | None = None,
) -> str:
    with _state_file(root) as path, _session() as session:
        access = _access_token(session, path, _read_state(path))
        headers = {"Authorization": f"Bearer {access}"}
        body: _ResponseBody = {
            "model": _select_model(session, headers), "instructions": instructions,
            "input": inputs, "store": False, "stream": True,
        }
        if journal_read is not None:
            body.update({
                "tools": [config.JOURNAL_TOOL], "parallel_tool_calls": False, "include": ["reasoning.encrypted_content"],
            })
        stream_headers = headers | {"Accept": "text/event-stream"}
        reads_left = config.JOURNAL_READS
        while True:
            at_limit = reads_left == 0
            if at_limit:
                body["tool_choice"] = "none"
            text, output = _response_turn(session, stream_headers, body)
            calls = [item for item in output if item.get("type") == "function_call"]
            if not calls:
                if not text:
                    raise UpstreamError("ChatGPT did not return a coaching explanation.")
                return text
            if journal_read is None or at_limit or len(calls) != 1:
                raise UpstreamError(config.BAD_STREAM)
            result = _journal_result(calls[0], journal_read)
            body = {**body, "input": [*body["input"], *output, result]}
            reads_left -= 1
