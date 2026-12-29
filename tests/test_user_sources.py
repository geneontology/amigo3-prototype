"""Bulk membership imports preserve independent grants and reject partial updates."""

import base64
import hashlib
import json
import sys

import httpx
import pytest

from deploy import goc_users, user_sources
from tests.test_goc_users import github, policy


@pytest.mark.parametrize(
    "content",
    ["- Alice\n- bob\n", "users: [Alice, bob]\n", "- accounts: {github: Alice}\n- accounts: {github: bob}\n"],
)
def test_local_yaml_formats_and_checksum(tmp_path, content):
    path = tmp_path / "users.yaml"
    path.write_text(content)
    result = goc_users.compile_user_source(str(path), fetch=github)
    assert result["github_accounts"] == {"alice": 1, "bob": 2}
    assert result["location"] == str(path)
    assert result["sha256"] == hashlib.sha256(content.encode()).hexdigest()


def test_github_repo_source_pins_default_branch_before_reading():
    calls = []

    def fetch(path):
        calls.append(path)
        if path == "repos/example/team":
            return {"default_branch": "main"}
        if path == "repos/example/team/commits/main":
            return {"sha": "f" * 40}
        if path == f"repos/example/team/contents/users.yaml?ref={'f' * 40}":
            return {"encoding": "base64", "content": base64.b64encode(b"- bob\n").decode()}
        return github(path)

    result = goc_users.compile_user_source("github://example/team", fetch)
    assert result["commit"] == "f" * 40
    assert result["github_accounts"] == {"bob": 2}
    assert len(calls) == 4


@pytest.mark.parametrize("failure", ["missing", "organization", "api"])
def test_bulk_resolution_failure_does_not_replace_policy(tmp_path, monkeypatch, failure):
    path = tmp_path / "policy.json"
    path.write_text(policy().model_dump_json())
    original = path.read_bytes()
    users = tmp_path / "users.yaml"
    users.write_text("- alice\n- bob\n")

    def fetch(url):
        if url == "users/alice":
            return github(url)
        if failure == "missing":
            raise goc_users.MissingGitHubAccount(url)
        if failure == "organization":
            return {"type": "Organization", "id": 2}
        raise RuntimeError("GitHub API unavailable")

    monkeypatch.setattr(goc_users, "github", fetch)
    monkeypatch.setattr(
        sys, "argv", ["goc_users.py", "--policy", str(path), "--users-source", f"team={users}", "--write"]
    )
    with pytest.raises((ValueError, RuntimeError)):
        goc_users.main()
    assert path.read_bytes() == original


def test_github_explicit_ref_and_nested_path():
    def fetch(path):
        if path == "repos/example/team/commits/release%2Fpilot":
            return {"sha": "a" * 40}
        assert path == f"repos/example/team/contents/config/users.yaml?ref={'a' * 40}"
        return {"encoding": "base64", "content": "LSBib2IK\n"}

    content, source = user_sources.load_source(
        "github://example/team/config/users.yaml?ref=release/pilot", fetch
    )
    assert content == "- bob\n"
    assert source["path"] == "config/users.yaml"


def test_https_download_redirect_checksum_and_failures(monkeypatch):
    def serve(request):
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "/users.yaml"})
        if request.url.path == "/downgrade":
            return httpx.Response(302, headers={"location": "http://example.org/users.yaml"})
        if request.url.path == "/large":
            return httpx.Response(200, content=b"x" * (user_sources.MAX_BYTES + 1))
        if request.url.path == "/missing":
            return httpx.Response(404)
        return httpx.Response(200, content=b"- bob\n")

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(serve), **kwargs)
    )
    content, source = user_sources.load_source("https://example.org/redirect", github)
    assert content == "- bob\n"
    assert source["sha256"] == hashlib.sha256(b"- bob\n").hexdigest()
    for location in (
        "https://example.org/downgrade",
        "https://example.org/large",
        "http://example.org/users.yaml",
        "https://user:secret@example.org/users.yaml",
    ):
        with pytest.raises(ValueError):
            user_sources.load_source(location, github)
    with pytest.raises(httpx.HTTPStatusError):
        user_sources.load_source("https://example.org/missing", github)


def test_named_source_refresh_removal_and_overlap():
    old = goc_users.update_members(
        policy(),
        add_users=["bob"],
        fetch=github,
        user_sources={"team": {"location": "/tmp/team.yaml", "github_accounts": {"bob": 2, "carol": 3}}},
    )
    refreshed = goc_users.update_members(
        old, user_sources={"team": {"location": "/tmp/team.yaml", "github_accounts": {"dave": 4}}}
    )
    assert refreshed.member_ids == [1, 2, 4]
    roster_refresh = goc_users.update_members(refreshed, {"github_accounts": {"eve": 5}})
    assert roster_refresh.member_ids == [2, 4, 5]
    removed = goc_users.update_members(roster_refresh, remove_sources=["team"])
    assert removed.member_ids == [2, 5]
    assert old.member_ids == [1, 2, 3]
    with pytest.raises(ValueError, match="No additional source"):
        goc_users.update_members(removed, remove_sources=["team"])
    with pytest.raises(ValueError, match="update and remove"):
        goc_users.update_members(old, remove_sources=["team"], user_sources={"team": {}})


def test_source_identity_changes_fail_across_all_grant_types():
    old = goc_users.update_members(policy(), user_sources={"team": {"github_accounts": {"bob": 2}}})
    with pytest.raises(ValueError, match="identity changed"):
        goc_users.update_members(old, user_sources={"team": {"github_accounts": {"bob": 99}}})
    with pytest.raises(ValueError, match="Conflicting GitHub identities"):
        goc_users.update_members(old, add_users=["bob"], fetch=lambda _: {"type": "User", "id": 99})


def test_cli_bulk_preview_refresh_and_failure_are_atomic(tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    path.write_text(policy().model_dump_json())
    users = tmp_path / "team.yaml"
    users.write_text("- bob\n")
    monkeypatch.setattr(goc_users, "github", github)
    monkeypatch.setattr(goc_users, "compile_members", lambda: pytest.fail("Unexpected GOC fetch"))

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["goc_users.py", "--policy", str(path), *args])
        goc_users.main()

    original = path.read_bytes()
    run("--users-source", f"team={users}")
    assert path.read_bytes() == original
    run("--users-source", f"team={users}", "--write")
    assert json.loads(path.read_text())["member_ids"] == [1, 2]
    saved = path.read_bytes()
    for bad in ("[]", "<html>Not a user list</html>", "- accounts: {github: 123}"):
        users.write_text(bad)
        with pytest.raises(ValueError):
            run("--refresh-users", "--write")
        assert path.read_bytes() == saved
    users.write_text("- alice\n")
    run("--refresh-users", "--write")
    assert json.loads(path.read_text())["member_ids"] == [1]
    run("--remove-source", "team", "--write")
    assert json.loads(path.read_text())["source"]["additional_sources"] == {}
