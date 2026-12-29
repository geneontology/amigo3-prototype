"""Whole-site protection and fail-closed, live allowlist revocation."""

import json
import re
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from starlette.websockets import WebSocketDisconnect

from amigo3.api import create_app
from amigo3.auth import AuthConfig
from tests.test_auth import AGENT, HEADERS, ORIGIN, begin, client_for, github, sign_in


@pytest.fixture
def private_app(built_data, tmp_path):
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(json.dumps({"github_ids": [1]}))
    app = create_app(
        built_data,
        "duckdb",
        chat_command=AGENT,
        auth_config=AuthConfig("id", "secret", ORIGIN, "private", allowlist),
    )
    app.state.auth.transport = httpx.MockTransport(github)
    return app


def test_private_site_gates_pages_data_docs_and_assets(private_app):
    with client_for(private_app) as client:
        response = client.get("/genes/example?tab=references", headers={"accept": "text/html"})
        assert response.status_code == 303
        assert response.headers["location"].startswith("/auth/github?return_to=")
        for path in [
            "/",
            "/api/collections",
            "/api/health",
            "/docs",
            "/openapi.json",
            "/auth.js",
            "/api/report-assets/example",
            "/api/snapshots/example",
        ]:
            result = client.get(path)
            assert result.status_code == 401, path
            assert result.headers["cache-control"] == "no-store"
        assert client.post("/api/query", json={"collection": "genes"}).status_code == 401
        assert client.get("/api/me").json()["user"] is None
        assert sign_in(client, "bob").status_code == 403
        assert client.get("/api/collections").status_code == 401
        assert sign_in(client, "alice", "/").status_code == 303
        versioned = re.search(r'"(/app\.js\?v=[a-f0-9]{16})"', client.get("/").text)[1]
        for path in ["/", "/api/collections", "/auth.js", versioned, "/docs"]:
            result = client.get(path)
            assert result.status_code == 200, path
            assert result.headers["cache-control"] == "no-store"
        assert client.post("/auth/logout", headers=HEADERS).status_code == 200
        assert client.get("/").status_code == 401


@pytest.fixture
def raw_get(private_app):
    """Send a request target to a real server unchanged; HTTP clients normalize paths."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address = listener.getsockname()
        server = uvicorn.Server(uvicorn.Config(private_app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()

        def get(target, accept="*/*"):
            with socket.create_connection(address, timeout=10) as connection:
                connection.sendall(
                    f"GET {target} HTTP/1.1\r\nHost: localhost\r\nAccept: {accept}\r\n"
                    "Connection: close\r\n\r\n".encode()
                )
                response = b"".join(iter(lambda: connection.recv(65536), b""))
            head = response.split(b"\r\n\r\n")[0].decode().split("\r\n")
            fields = (line.split(": ", 1) for line in head[1:])
            return int(head[0].split()[1]), {name.lower(): value for name, value in fields}

        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.01)
            yield get
        finally:
            server.should_exit = True
            thread.join(timeout=10)


# Each names a packaged file or a data route once "%", "." and ".." are resolved.
DISGUISES = [
    "/gene.html",
    "//gene.html",
    "/./gene.html",
    "/%67ene.html",
    "/api/me/../../gene.html",
    "/api/me/%2e%2e/%2e%2e/gene.html",
    "/api/me%2f..%2f..%2fgene.html",
    "/api/me%3F/../../gene.html",
    "/api/me%3f/../../app.js",
    "/api/me%3F/%2e%2e/%2e%2e/styles.css",
    "/api/me%3F%2f..%2f..%2fgene.html",
    "/api/me%23/../../gene.html",
    "/api/me;/../../gene.html",
    "/api/me%00/../../gene.html",
    "/api/me%5C..%5C..%5Cgene.html",
    "/auth/github%3F/../../gene.html",
    "/auth/github/callback%3F/../../../gene.html",
    "/auth/logout%3F/../../gene.html",
    "/api/me%3F/../manifest",
    "/api/me/",
    "/api/me%3F",
    "/api/me%252F..%252Fgene.html",
]


def test_disguised_paths_do_not_pass_the_gate(raw_get):
    assert raw_get("/api/me")[0] == 200
    assert {target: raw_get(target)[0] for target in DISGUISES} == dict.fromkeys(DISGUISES, 401)


def test_login_redirect_keeps_encoded_paths(raw_get):
    for target in ["/genes/a%3Fb%23c%25d?tab=x&y=%26", "/genes/HGNC:1"]:
        status, headers = raw_get(target, "text/html")
        assert status == 303
        assert parse_qs(urlsplit(headers["location"]).query)["return_to"] == [target]


@pytest.mark.parametrize("replacement", ['{"github_ids": []}', '{"github_ids": [true]}', "malformed", None])
def test_allowlist_change_revokes_existing_cookie(private_app, replacement):
    with client_for(private_app) as client:
        sign_in(client)
        path = private_app.state.auth.config.allowlist_file
        if replacement is None:
            path.unlink()
        else:
            path.write_text(replacement)
        assert client.get("/api/collections").status_code == 401
        assert not private_app.state.auth.sessions
        assert sign_in(client).status_code == 403


def test_revocation_terminates_connected_chat_without_http_request(private_app, monkeypatch):
    pytest.importorskip("mcp")
    monkeypatch.setattr("amigo3.auth.ALLOWLIST_POLL_SECONDS", 0.05)
    with client_for(private_app) as client:
        sign_in(client)
        with client.websocket_connect(
            "ws://localhost/api/chat/acp?connection=" + "c" * 32, headers=HEADERS
        ) as socket:
            assert socket.receive_json()["method"] == "amigo/restore"
            private_app.state.auth.config.allowlist_file.write_text('{"github_ids": []}')
            with pytest.raises(WebSocketDisconnect) as error:
                while True:
                    socket.receive_json()
            assert error.value.code == 4401
        assert not private_app.state.chat_sessions


def test_private_cancel_does_not_redirect_back_into_login(private_app):
    with client_for(private_app) as client:
        state = begin(client)["state"][0]
        result = client.get("/auth/github/callback", params={"state": state, "error": "access_denied"})
        assert result.status_code == 401
        assert "location" not in result.headers


def test_private_configuration_requires_credentials_and_allowlist(monkeypatch):
    for name in [
        "AMIGO3_GITHUB_CLIENT_ID",
        "AMIGO3_GITHUB_CLIENT_SECRET",
        "AMIGO3_AUTH_ORIGIN",
        "AMIGO3_GITHUB_ALLOWLIST_FILE",
    ]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AMIGO3_SITE_ACCESS", "private")
    with pytest.raises(ValueError, match="require GitHub"):
        AuthConfig.from_env()
    with pytest.raises(ValueError, match="require AMIGO3_GITHUB_ALLOWLIST_FILE"):
        AuthConfig("id", "secret", ORIGIN, "private")


def test_public_browsing_can_still_require_allowlisted_logins(built_data, tmp_path):
    path = tmp_path / "allowlist.json"
    path.write_text('{"github_ids": [1]}')
    app = create_app(built_data, "duckdb", auth_config=AuthConfig("id", "secret", ORIGIN, "public", path))
    app.state.auth.transport = httpx.MockTransport(github)
    with client_for(app) as client:
        assert client.get("/").status_code == 200
        assert sign_in(client, "bob").status_code == 403
        assert sign_in(client, "alice").status_code == 303
