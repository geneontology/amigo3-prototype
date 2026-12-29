"""Optional GitHub sign-in with bounded, process-local sessions (no database)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from amigo3.chat_access import eligibility, eligible, read_policy

SESSION_COOKIE = "amigo3_session"
FLOW_COOKIE = "amigo3_oauth"
FLOW_TTL = 600
# The pending login travels in a cookie, which browsers limit to about 4 KB in all.
MAX_RETURN_BYTES = 2800
SESSION_TTL = 8 * 60 * 60
MAX_ENTRIES = 1000
ALLOWLIST_POLL_SECONDS = 5


@dataclass(frozen=True)
class AuthConfig:
    client_id: str
    client_secret: str = field(repr=False)
    origin: str = "http://127.0.0.1:8030"
    site_access: str = "public"
    allowlist_file: Path | None = None
    chat_policy_file: Path | None = None

    def __post_init__(self):
        if self.site_access not in {"public", "private"}:
            raise ValueError("AMIGO3_SITE_ACCESS must be public or private")
        if self.site_access == "private" and self.allowlist_file is None:
            raise ValueError("Private sites require AMIGO3_GITHUB_ALLOWLIST_FILE")
        if self.allowlist_file is not None:
            read_allowlist(self.allowlist_file)  # Refuse invalid initial configuration.
        if self.chat_policy_file is not None:
            read_policy(self.chat_policy_file)
        url = urlsplit(self.origin)
        if (
            not self.client_id
            or not self.client_secret
            or url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username
            or url.password
            or url.path
            or url.query
            or url.fragment
            or (url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"})
        ):
            raise ValueError(
                "GitHub auth requires credentials and an HTTPS origin (HTTP allowed on loopback)"
            )

    @classmethod
    def from_env(cls):
        names = ("AMIGO3_GITHUB_CLIENT_ID", "AMIGO3_GITHUB_CLIENT_SECRET", "AMIGO3_AUTH_ORIGIN")
        values = [os.environ.get(name, "") for name in names]
        access = os.environ.get("AMIGO3_SITE_ACCESS", "public")
        allowlist = os.environ.get("AMIGO3_GITHUB_ALLOWLIST_FILE", "")
        chat_policy = os.environ.get("AMIGO3_CHAT_POLICY_FILE", "")
        if not any(values):
            if access != "public" or allowlist or chat_policy:
                raise ValueError("Site access restrictions require GitHub login credentials")
            return None
        if not all(values):
            raise ValueError("Set all of " + ", ".join(names) + " to enable GitHub login")
        return cls(
            *values,
            site_access=access,
            allowlist_file=Path(allowlist) if allowlist else None,
            chat_policy_file=Path(chat_policy) if chat_policy else None,
        )

    @property
    def callback(self):
        return self.origin + "/auth/github/callback"


@dataclass
class LoginSession:
    user: dict
    expires: float
    # Separate from the bearer cookie; safe to use to namespace browser drafts.
    owner: str = field(default_factory=lambda: secrets.token_hex(16))
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    timer: asyncio.TimerHandle | None = None


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read_allowlist(path):
    """Numeric GitHub IDs survive handle changes. Empty lists deny everyone."""
    value = json.loads(Path(path).read_text())
    if (
        not isinstance(value, dict)
        or set(value) != {"github_ids"}
        or not isinstance(value["github_ids"], list)
        or any(type(i) is not int or i <= 0 for i in value["github_ids"])
    ):
        raise ValueError('Allowlist must be an object containing "github_ids": [positive integers]')
    return set(value["github_ids"])


def return_path(value):
    # Only root-relative navigation; reject browser URL normalization tricks.
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(c) < 32 for c in value)
    ):
        return "/"
    if value.split("?", 1)[0].startswith("/auth/"):
        return "/"
    return value


def base64url(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


class Auth:
    def __init__(self, config):
        self.config = config
        self.flow_key = secrets.token_bytes(32)  # New at every start, which cancels pending logins.
        self.used_flows = {}  # State to expiry, so that each callback works once.
        self.sessions = {}
        self.on_end = None
        self.transport = None  # Injectable HTTP transport for offline integration tests.

    def allowlist(self):
        """One file read; None means no allowlist is configured."""
        # A hosted public site accepts identities independently of their chat tier.
        if self.config and self.config.site_access == "public" and self.config.chat_policy_file:
            return None
        if not self.config or self.config.allowlist_file is None:
            return None
        try:
            return read_allowlist(self.config.allowlist_file)
        except (OSError, ValueError):
            # Missing or malformed updates must never open access.
            return set()

    def allowed(self, user):
        ids = self.allowlist()
        return ids is None or user["id"] in ids

    def chat_allowed(self, user):
        if self.config and self.config.chat_policy_file:
            return bool(user and eligible(self.config.chat_policy_file, user["id"]))
        return True

    async def revoke_disallowed(self):
        if not self.sessions:
            return
        ids, policy = self.allowlist(), self.config.chat_policy_file
        may_chat = eligibility(policy) if policy else lambda user_id: True
        for key, session in list(self.sessions.items()):
            if ids is not None and session.user["id"] not in ids:
                await self.end(key)
            elif not may_chat(session.user["id"]) and self.on_end:
                # Membership revocation stops running work without signing the user out.
                await self.on_end(session.owner)

    async def watch_allowlist(self):
        while True:
            await asyncio.sleep(ALLOWLIST_POLL_SECONDS)
            await self.revoke_disallowed()

    def session(self, connection, check_allowlist=True):
        token = connection.cookies.get(SESSION_COOKIE, "")
        session = self.sessions.get(digest(token)) if token else None
        return (
            session
            if session
            and session.expires > time.monotonic()
            and not session.ended.is_set()
            and (not check_allowlist or self.allowed(session.user))
            else None
        )

    def require(self, connection):
        session = self.session(connection)
        if self.config and session is None:
            raise HTTPException(401, "Sign in with GitHub to use chat")
        if session and not self.chat_allowed(session.user):
            raise HTTPException(403, "Chat is currently available to approved GOC users only")
        return session

    def owner(self, connection):
        session = self.require(connection)
        return session.owner if session else None

    async def end(self, key):
        session = self.sessions.pop(key, None)
        if session:
            session.ended.set()
            if session.timer:
                session.timer.cancel()
            if self.on_end:
                await self.on_end(session.owner)

    def flow_secret(self, purpose, pending):
        """The OAuth state or PKCE verifier of a pending login; only this process can derive it."""
        return base64url(hmac.digest(self.flow_key, f"{purpose}:{pending}".encode(), "sha256"))

    def begin_flow(self, return_to):
        """The cookie value of a new pending login. Nothing is stored, so no table can fill up."""
        if len(return_to.encode()) > MAX_RETURN_BYTES:
            return_to = return_to.split("?", 1)[0].split("#", 1)[0]
        if len(return_to.encode()) > MAX_RETURN_BYTES:
            return_to = "/"
        expires = int(time.time()) + FLOW_TTL
        return f"{secrets.token_urlsafe(32)}.{expires}.{base64url(return_to.encode())}"

    def consume_flow(self, pending, state):
        """The return path of an unexpired, unused login begun in this browser, or None."""
        # The state is a MAC of the cookie, so a match proves both are ours and belong together.
        if not secrets.compare_digest(state.encode(), self.flow_secret("state", pending).encode()):
            return None
        _, expires, return_to = pending.split(".")
        now, expires = time.time(), int(expires)
        if expires <= now or state in self.used_flows:
            return None
        self.used_flows = {k: v for k, v in self.used_flows.items() if v > now}
        if len(self.used_flows) >= MAX_ENTRIES:
            # Never refuse a login for this: GitHub also accepts each code only once.
            del self.used_flows[next(iter(self.used_flows))]
        self.used_flows[state] = expires
        return base64.urlsafe_b64decode(return_to + "==").decode()

    def check_origin(self, request, mutation=False):
        if not self.config:
            raise HTTPException(404, "GitHub login is not configured")
        if request.headers.get("host") != urlsplit(self.config.origin).netloc:
            raise HTTPException(400, "Use the configured login origin")
        if mutation and (
            request.headers.get("origin") != self.config.origin
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            raise HTTPException(403, "A same-origin request is required")

    def cookie(self, response, name, value, ttl, path="/"):
        response.set_cookie(
            name,
            value,
            max_age=ttl,
            httponly=True,
            secure=self.config.origin.startswith("https:"),
            samesite="lax",
            path=path,
        )


def attach_auth(app, config):
    auth = Auth(config)
    app.state.auth = auth

    @app.middleware("http")
    async def private_responses(request, call_next):
        await auth.revoke_disallowed()
        private = bool(config and config.site_access == "private")
        # The path the router matches. request.url parses the decoded path again, so an encoded
        # "?" would end it early and let the gate approve a different path than the one served.
        path = request.scope["path"]
        public_route = path in {"/auth/github", "/auth/github/callback", "/auth/logout", "/api/me"}
        # Surviving sessions were checked against the allowlist read just above.
        if private and not public_route and auth.session(request, check_allowlist=False) is None:
            if request.method in {"GET", "HEAD"} and "text/html" in request.headers.get("accept", ""):
                query = request.scope["query_string"].decode("latin-1")
                target = return_path(quote(path, safe="/:@!$&'()*+,;=") + ("?" + query if query else ""))
                response = RedirectResponse("/auth/github?" + urlencode({"return_to": target}), 303)
            else:
                response = JSONResponse(
                    {"detail": "Sign in with an approved GitHub account"}, status_code=401
                )
        else:
            response = await call_next(request)
        if private or path.startswith(("/auth/", "/api/chat/")) or path == "/api/me":
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/api/me")
    async def me(request: Request):
        session = auth.session(request)
        return {
            "login_enabled": bool(config),
            "user": session.user if session else None,
            "session_key": session.owner if session else None,
            "chat_allowed": bool(session and auth.chat_allowed(session.user)),
        }

    @app.get("/auth/github")
    async def login(request: Request, return_to: str = "/"):
        auth.check_origin(request)
        # Starting another flow in this browser replaces its cookie, invalidating the previous attempt.
        pending = auth.begin_flow(return_path(return_to))
        verifier = auth.flow_secret("verifier", pending)
        response = RedirectResponse(
            "https://github.com/login/oauth/authorize?"
            + urlencode(
                {
                    "client_id": config.client_id,
                    "redirect_uri": config.callback,
                    "state": auth.flow_secret("state", pending),
                    "code_challenge": base64url(hashlib.sha256(verifier.encode()).digest()),
                    "code_challenge_method": "S256",
                }
            ),
            status_code=302,
        )
        auth.cookie(response, FLOW_COOKIE, pending, FLOW_TTL, "/auth")
        return response

    @app.get("/auth/github/callback")
    async def callback(request: Request, state: str = "", code: str = "", error: str = ""):
        auth.check_origin(request)
        pending = request.cookies.get(FLOW_COOKIE, "")
        return_to = auth.consume_flow(pending, state)  # Also for cancellations and failed exchanges.
        if return_to is None:
            raise HTTPException(400, "Login expired or invalid. Start sign-in again.")
        if error or not code:
            # Do not redirect a private site back into an automatic login loop.
            response = (
                JSONResponse({"detail": "GitHub sign-in cancelled"}, status_code=401)
                if config.site_access == "private"
                else RedirectResponse("/?login_error=cancelled", status_code=303)
            )
        else:
            try:
                async with httpx.AsyncClient(timeout=10, transport=auth.transport) as client:
                    token_response = await client.post(
                        "https://github.com/login/oauth/access_token",
                        headers={"Accept": "application/json"},
                        data={
                            "client_id": config.client_id,
                            "client_secret": config.client_secret,
                            "code": code,
                            "redirect_uri": config.callback,
                            "code_verifier": auth.flow_secret("verifier", pending),
                        },
                    )
                    token_response.raise_for_status()
                    token = token_response.json().get("access_token")
                    if not isinstance(token, str) or not token:
                        raise ValueError("Token exchange failed")
                    profile_response = await client.get(
                        "https://api.github.com/user",
                        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"},
                    )
                    profile_response.raise_for_status()
                    profile = profile_response.json()
                    if type(profile.get("id")) is not int or not isinstance(profile.get("login"), str):
                        raise ValueError("Invalid GitHub identity")
            except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                response = JSONResponse(
                    {"detail": "GitHub sign-in failed. Please start sign-in again."}, status_code=502
                )
            else:
                # Tokens are used only for identification, never persisted or sent to the browser.
                old = request.cookies.get(SESSION_COOKIE)
                if old:
                    await auth.end(digest(old))
                if not auth.allowed(profile):
                    response = JSONResponse(
                        {"detail": "This GitHub account is not approved"}, status_code=403
                    )
                    response.delete_cookie(SESSION_COOKIE)
                    response.delete_cookie(FLOW_COOKIE, path="/auth")
                    return response
                if len(auth.sessions) >= MAX_ENTRIES:
                    raise HTTPException(503, "Too many active logins; try again later")
                token = secrets.token_urlsafe(32)
                key = digest(token)
                session = LoginSession(
                    {"id": profile["id"], "login": profile["login"]}, time.monotonic() + SESSION_TTL
                )
                auth.sessions[key] = session
                session.timer = asyncio.get_running_loop().call_later(
                    SESSION_TTL,
                    lambda: asyncio.create_task(auth.end(key)),
                )
                response = RedirectResponse(return_to, status_code=303)
                auth.cookie(response, SESSION_COOKIE, token, SESSION_TTL)
        response.delete_cookie(FLOW_COOKIE, path="/auth")
        return response

    @app.post("/auth/logout")
    async def logout(request: Request):
        auth.check_origin(request, mutation=True)
        await auth.end(digest(request.cookies.get(SESSION_COOKIE, "")))
        response = JSONResponse({"signed_out": True})
        response.delete_cookie(SESSION_COOKIE)
        return response

    previous_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with previous_lifespan(app) as state:
            watcher = (
                asyncio.create_task(auth.watch_allowlist())
                if config and (config.allowlist_file or config.chat_policy_file)
                else None
            )
            try:
                yield state
            finally:
                if watcher:
                    watcher.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await watcher
                for key in list(auth.sessions):
                    await auth.end(key)

    app.router.lifespan_context = lifespan
    return auth
