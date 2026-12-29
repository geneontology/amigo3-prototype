"""Membership and budgets remain closed across retries, races and restarts."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from amigo3.chat_access import BudgetExceeded, BudgetLedger, ChatPolicy, eligible, read_policy
from deploy.goc_users import MissingGitHubAccount, compile_members, github_handles


def policy(**overrides):
    return ChatPolicy(member_ids=[1], member_daily_cents=1, site_daily_cents=2, **overrides)


def test_members_and_future_public_allowance(tmp_path):
    path = tmp_path / "policy.json"
    assert not eligible(path, 1)
    path.write_text(policy().model_dump_json())
    assert eligible(path, 1) and not eligible(path, 2)
    path.write_text(policy(public_daily_cents=1).model_dump_json())
    assert eligible(path, 2)
    for content in ("bad", '{"member_ids":[true]}'):
        path.write_text(content)
        assert not eligible(path, 1)


def test_budget_survives_restart_and_settles_once(tmp_path):
    path = tmp_path / "budget.sqlite"
    ledger = BudgetLedger(path)
    reservation = ledger.reserve(1, 10_000, policy())
    restarted = BudgetLedger(path)
    with pytest.raises(BudgetExceeded):
        restarted.reserve(1, 1, policy())
    restarted.settle(reservation, 3_000)
    restarted.reserve(1, 7_000, policy())
    with pytest.raises(ValueError):
        restarted.settle(reservation, 0)
    with pytest.raises(BudgetExceeded):
        restarted.reserve(2, 1, policy())


def test_concurrent_reservations_enforce_site_budget(tmp_path):
    ledger = BudgetLedger(tmp_path / "budget.sqlite")
    p = policy(public_daily_cents=1)

    def spend(user):
        try:
            return ledger.reserve(user, 10_000, p)
        except BudgetExceeded:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(spend, range(1, 9)))
    assert sum(result is not None for result in results) == 2


def test_day_rollover_and_unknown_usage_stays_reserved(tmp_path):
    ledger = BudgetLedger(tmp_path / "budget.sqlite")
    ledger.reserve(1, 10_000, policy(), day="2026-01-01")
    with pytest.raises(BudgetExceeded):
        ledger.reserve(1, 1, policy(), day="2026-01-01")
    ledger.reserve(1, 10_000, policy(), day="2026-01-02")


def test_users_yaml_requires_github_account_not_just_a_name():
    assert github_handles(
        "- nickname: Legacy\n- accounts: {github: Alice}\n- accounts: {github: alice}\n"
    ) == ["alice"]
    for value in ("[]", "{}", "- accounts: {github: 'https://github.com/alice'}"):
        with pytest.raises(ValueError):
            github_handles(value)


def test_import_pins_source_and_excludes_unresolvable_accounts():
    import base64

    paths = []

    def fetch(path):
        paths.append(path)
        if path.endswith("commits/master"):
            return {"sha": "a" * 40}
        if "/contents/" in path:
            return {
                "content": base64.b64encode(
                    b"- accounts: {github: Alice}\n- accounts: {github: Gone}\n"
                ).decode()
            }
        if path == "users/alice":
            return {"type": "User", "id": 1}
        raise MissingGitHubAccount(path)

    source = compile_members(fetch)
    assert source["github_accounts"] == {"alice": 1}
    assert source["unresolved_accounts"] == ["gone"]
    assert any(path.endswith("?ref=" + "a" * 40) for path in paths)


def test_public_login_is_separate_from_chat_membership(built_data, tmp_path):
    import httpx

    from amigo3.api import create_app
    from amigo3.auth import AuthConfig
    from tests.test_auth import AGENT, HEADERS, ORIGIN, chat_refusal, client_for, github, sign_in

    path = tmp_path / "policy.json"
    path.write_text(policy().model_dump_json())
    app = create_app(
        built_data,
        "duckdb",
        chat_command=AGENT,
        auth_config=AuthConfig("id", "secret", ORIGIN, chat_policy_file=path),
    )
    app.state.auth.transport = httpx.MockTransport(github)
    with client_for(app) as client:
        assert sign_in(client, "bob").status_code == 303
        assert client.get("/api/me").json()["user"]["login"] == "bob"
        assert not client.get("/api/me").json()["chat_allowed"]
        assert client.get("/").status_code == 200
        assert not client.get("/api/chat/config").json()["enabled"]
        assert client.get("/api/chat/sessions").status_code == 403
        assert client.post("/api/chat/render", json={"text": "hi"}, headers=HEADERS).status_code == 403
        assert chat_refusal(client) == (4403, "Chat is currently available to approved GOC users only")
        assert not app.state.chat_sessions
        path.write_text(policy(public_daily_cents=1).model_dump_json())
        assert client.get("/api/me").json()["chat_allowed"]
        assert client.get("/api/chat/sessions").status_code == 200
        path.unlink()
        assert client.get("/api/chat/sessions").status_code == 403
        assert client.get("/api/me").json()["user"]["login"] == "bob"


def test_policy_is_read_once_per_request_however_many_are_signed_in(built_data, tmp_path, monkeypatch):
    from amigo3.api import create_app
    from amigo3.auth import AuthConfig, LoginSession
    from tests.test_auth import ORIGIN, client_for

    path = tmp_path / "policy.json"
    path.write_text(policy().model_dump_json())
    app = create_app(
        built_data, "duckdb", auth_config=AuthConfig("id", "secret", ORIGIN, chat_policy_file=path)
    )
    reads, ended = [], []
    monkeypatch.setattr("amigo3.chat_access.read_policy", lambda p: reads.append(p) or read_policy(p))
    with client_for(app) as client:
        for user in range(1, 21):
            app.state.auth.sessions[str(user)] = LoginSession(
                {"id": user, "login": "x"}, float("inf"), owner=str(user)
            )

        async def on_end(owner):
            ended.append(owner)

        app.state.auth.on_end = on_end
        client.get("/")
        assert len(reads) == 1
        assert ended == [str(user) for user in range(2, 21)]  # Only account 1 is a member.
        ended.clear()
        path.unlink()
        client.get("/")
        assert len(reads) == 2 and len(ended) == 20
        app.state.auth.sessions.clear()
        client.get("/")
        assert len(reads) == 2


def test_membership_revocation_stops_running_agent(built_data, tmp_path, monkeypatch):
    import httpx

    from amigo3.api import create_app
    from amigo3.auth import AuthConfig
    from tests.test_auth import AGENT, HEADERS, ORIGIN, client_for, github, sign_in

    pytest.importorskip("mcp")
    monkeypatch.setattr("amigo3.auth.ALLOWLIST_POLL_SECONDS", 0.05)
    path = tmp_path / "policy.json"
    path.write_text(policy().model_dump_json())
    app = create_app(
        built_data,
        "duckdb",
        chat_command=AGENT,
        auth_config=AuthConfig("id", "secret", ORIGIN, chat_policy_file=path),
    )
    app.state.auth.transport = httpx.MockTransport(github)
    with client_for(app) as client:
        sign_in(client)
        key = "a" * 32
        with client.websocket_connect(
            "ws://localhost/api/chat/acp?connection=" + key, headers=HEADERS
        ) as socket:
            socket.receive_json()
            agent = app.state.chat_sessions[key]
            path.write_text(policy().model_copy(update={"member_ids": []}).model_dump_json())
            assert socket.receive_json()["method"] == "amigo/ended"

        # The reader can announce EOF before close() has reaped the process.
        # Wait for the revocation task itself; do not trigger cleanup here.
        async def wait_for_cleanup():
            async with asyncio.timeout(5):
                while not agent.cleaned_up:
                    await asyncio.sleep(0.01)

        client.portal.call(wait_for_cleanup)
        assert agent.process.returncode is not None
        assert key not in app.state.chat_sessions
        assert client.get("/api/me").json()["user"]["login"] == "alice"
