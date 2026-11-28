import asyncio
import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
SIGN_IN_SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"


class ChatGPTError(RuntimeError):
    pass


def _save(path: Path, value: dict):
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(value, file)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


async def _exchange(http: httpx.AsyncClient, fields: dict) -> dict:
    try:
        response = await http.post(TOKEN_URL, data={**fields, "resource": RESOURCE})
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ChatGPTError("openai не завершил авторизацию. повтори вход в chatgpt.") from exc


class ChatGPTSession:
    def __init__(self, directory: Path):
        self.path = directory / "chatgpt-session.json"
        self.host_path = directory / "chatgpt-host.json"
        self.lock = asyncio.Lock()

    def _profile(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ChatGPTError("сначала выполни python -m gogi --chatgpt-login.") from exc

    def host_id(self) -> str:
        if not self.host_path.exists():
            _save(self.host_path, {"id": uuid.uuid4().urn})
        return json.loads(self.host_path.read_text(encoding="utf-8"))["id"]

    async def sign_in(self):
        previous = self._profile() if self.path.exists() else {}
        host_id = self.host_id()
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe()
        nonce = secrets.token_urlsafe()
        callback = {}
        existing_id = previous.get("client_id")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def setup(self):
                self.request.settimeout(2)
                super().setup()

            def do_GET(self):
                url = urlsplit(self.path)
                fields = parse_qs(url.query)
                if (
                    url.path != "/auth/callback"
                    or not secrets.compare_digest(fields.get("state", [""])[0].encode(), state.encode())
                ):
                    self.send_error(404)
                    return
                callback.update({name: values[0] for name, values in fields.items()})
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write("можно закрыть вкладку и вернуться в терминал.".encode())

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.timeout = 0.5
            redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
            params = {
                "client_id": existing_id or "dynamic_agent_client",
                "ext_agent_host_id": host_id,
                "response_type": "code",
                "redirect_uri": redirect,
                "scope": SIGN_IN_SCOPE,
                "resource": RESOURCE,
                "state": state,
                "nonce": nonce,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            }
            if not existing_id:
                params["agent_name_hint"] = "gogigram"
            url = f"{ISSUER}/api/accounts/authorize?{urlencode(params)}"
            print(f"открой ссылку и разреши gogigram использовать тариф chatgpt:\n{url}", flush=True)
            deadline = time.monotonic() + 240
            while not callback and time.monotonic() < deadline:
                await asyncio.to_thread(server.handle_request)

        code = callback.get("code")
        client_id = callback.get("client_id", existing_id)
        if not code or callback.get("error"):
            raise ChatGPTError("вход не подтверждён. повтори --chatgpt-login.")
        if not client_id or client_id == "dynamic_agent_client" or (existing_id and existing_id != client_id):
            raise ChatGPTError("openai не подтвердил регистрацию приложения.")

        async with httpx.AsyncClient(timeout=15) as http:
            tokens = await _exchange(http, {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect,
            })
            scopes = tokens.get("scope", "")
            if PLAN_SCOPE not in scopes.split():
                raise ChatGPTError("в браузере не разрешено использование тарифа chatgpt.")
            try:
                id_token = tokens["id_token"]
                keys = jwt.PyJWKClient(f"{ISSUER}/.well-known/jwks.json", timeout=15)
                signing_key = await asyncio.to_thread(keys.get_signing_key_from_jwt, id_token)
                identity = jwt.decode(
                    id_token,
                    signing_key.key,
                    algorithms=["RS256"],
                    audience=client_id,
                    issuer=ISSUER,
                    options={"require": ["exp", "iat", "sub", "nonce"]},
                )
            except (KeyError, jwt.PyJWTError) as exc:
                raise ChatGPTError("не удалось проверить подлинность входа chatgpt.") from exc
            if identity["nonce"] != nonce or (previous and previous["subject"] != identity["sub"]):
                raise ChatGPTError("не удалось подтвердить выбранный аккаунт chatgpt.")
            profile = {
                "client_id": client_id,
                "subject": identity["sub"],
                "email": identity.get("email", ""),
                "id_token": id_token,
                "scope": scopes,
            }
            self._update(profile, tokens)
        print("chatgpt подключён." + (f" аккаунт: {profile['email']}" if profile["email"] else ""))

    def _update(self, profile: dict, tokens: dict):
        try:
            profile["access_token"] = tokens["access_token"]
            profile["refresh_token"] = tokens.get("refresh_token") or profile["refresh_token"]
            profile["expires_at"] = int(time.time()) + int(tokens["expires_in"])
            profile["scope"] = tokens.get("scope", profile["scope"])
        except (KeyError, ValueError, TypeError) as exc:
            raise ChatGPTError("openai вернул неполные данные авторизации.") from exc
        if PLAN_SCOPE not in profile["scope"].split():
            raise ChatGPTError("доступ к тарифу chatgpt отозван.")
        _save(self.path, profile)

    async def access_token(self, http: httpx.AsyncClient) -> str:
        async with self.lock:
            profile = self._profile()
            if profile["expires_at"] <= time.time() + 60:
                tokens = await _exchange(http, {
                    "grant_type": "refresh_token",
                    "client_id": profile["client_id"],
                    "refresh_token": profile["refresh_token"],
                })
                self._update(profile, tokens)
            return profile["access_token"]
