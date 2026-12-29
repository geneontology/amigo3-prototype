"""Additional pilot grants survive roster refreshes and remain pinned to IDs."""

import json
import sys

import pytest

from amigo3.chat_access import BudgetLedger, ChatPolicy, read_policy
from deploy import goc_users


def policy():
    return ChatPolicy(
        member_ids=[1],
        member_daily_cents=500,
        site_daily_cents=5000,
        public_daily_cents=10,
        source={"github_accounts": {"alice": 1}, "commit": "a" * 40, "unresolved_accounts": []},
    )


def github(path):
    return {"type": "User", "id": {"users/alice": 1, "users/bob": 2}[path]}


def test_additional_grants_survive_refresh_and_share_budget(tmp_path):
    original = policy()
    added = goc_users.update_members(original, add_users=["Bob", "bob"], fetch=github)
    assert added.member_ids == [1, 2]
    assert original.member_ids == [1]
    assert added.source["additional_github_accounts"] == {"bob": 2}
    assert added.allowance(2) == added.allowance(1) == 5_000_000
    assert added.allowance(3) == 100_000
    ledger = BudgetLedger(tmp_path / "spend.sqlite")
    ledger.reserve(2, 1_000_000, added)
    refreshed = goc_users.update_members(
        added, {"github_accounts": {"carol": 3}, "commit": "b" * 40, "unresolved_accounts": []}
    )
    assert refreshed.member_ids == [2, 3]
    assert refreshed.source["additional_github_accounts"] == {"bob": 2}
    assert refreshed.member_daily_cents == 500
    assert refreshed.site_daily_cents == 5000
    assert refreshed.public_daily_cents == 10
    assert ledger.usage(2)["used_or_reserved_usd"] == "1.000000"
    removed = goc_users.update_members(refreshed, remove_users=["Bob"])
    assert removed.member_ids == [3]
    assert removed.allowance(2) == 100_000  # Falls back to the configured public tier.


def test_remove_additional_grant_keeps_overlapping_goc_membership():
    added = goc_users.update_members(policy(), add_users=["alice"], fetch=github)
    removed = goc_users.update_members(added, remove_users=["alice"])
    assert removed.member_ids == [1]
    assert removed.source["additional_github_accounts"] == {}
    with pytest.raises(ValueError, match="No additional grant"):
        goc_users.update_members(removed, remove_users=["alice"])


def test_legacy_policy_can_import_roster_before_editing_grants():
    legacy = policy().model_copy(update={"source": {}})
    with pytest.raises(ValueError, match="Import the GOC roster"):
        goc_users.update_members(legacy, add_users=["bob"], fetch=github)
    imported = goc_users.update_members(legacy, policy().source, add_users=["bob"], fetch=github)
    assert imported.member_ids == [1, 2]


@pytest.mark.parametrize(
    "user", [{"type": "Organization", "id": 2}, {"type": "User", "id": True}, {"type": "User", "id": 0}]
)
def test_reject_non_user_or_invalid_identity(user):
    with pytest.raises(ValueError, match="individual GitHub account"):
        goc_users.update_members(policy(), add_users=["bob"], fetch=lambda _: user)


def test_missing_user_and_invalid_handles_fail_closed():
    def missing(_):
        raise goc_users.MissingGitHubAccount("missing")

    with pytest.raises(goc_users.MissingGitHubAccount):
        goc_users.update_members(policy(), add_users=["missing"], fetch=missing)
    with pytest.raises(ValueError, match="Invalid GitHub username"):
        goc_users.update_members(policy(), add_users=["https://github.com/bob"])
    with pytest.raises(ValueError, match="same username"):
        goc_users.update_members(policy(), add_users=["Bob"], remove_users=["bob"])


def test_recycled_handle_requires_review_on_add_and_roster_refresh():
    added = goc_users.update_members(policy(), add_users=["bob"], fetch=github)
    with pytest.raises(ValueError, match="identity changed"):
        goc_users.update_members(added, add_users=["bob"], fetch=lambda _: {"type": "User", "id": 99})
    with pytest.raises(ValueError, match="identity changed"):
        goc_users.update_members(added, {"github_accounts": {"bob": 99}})
    with pytest.raises(ValueError, match="identity changed"):
        goc_users.update_members(added, {"github_accounts": {"alice": 99}})


def test_cli_preview_write_and_refresh_preserve_grants(tmp_path, monkeypatch, capsys):
    path = tmp_path / "chat-policy.json"
    original = policy().model_dump_json()
    path.write_text(original)
    calls = []

    def fetch(url):
        calls.append(url)
        return github(url)

    # Defaults bind at definition time; the CLI must supply its current fetcher.
    monkeypatch.setattr(goc_users, "github", fetch)
    monkeypatch.setattr(goc_users, "compile_members", lambda: pytest.fail("Unexpected GOC refresh"))
    args = ["goc_users.py", "--policy", str(path), "--add-user", "Bob"]
    monkeypatch.setattr(sys, "argv", args)
    goc_users.main()
    assert path.read_text() == original
    assert '"bob": 2' in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", args + ["--write"])
    goc_users.main()
    assert read_policy(path).member_ids == [1, 2]
    assert path.stat().st_mode & 0o777 == 0o600
    assert calls == ["users/bob", "users/bob"]
    monkeypatch.setattr(
        goc_users,
        "compile_members",
        lambda: {"github_accounts": {"carol": 3}, "commit": "c" * 40, "unresolved_accounts": []},
    )
    monkeypatch.setattr(sys, "argv", ["goc_users.py", "--policy", str(path), "--write"])
    goc_users.main()
    saved = json.loads(path.read_text())
    assert saved["member_ids"] == [2, 3]
    assert saved["source"]["additional_github_accounts"] == {"bob": 2}
