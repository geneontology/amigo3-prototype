"""Cutover, rollback and chat staging without AWS calls or container mutations."""

import base64
import fcntl
import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_release import packaged_release, release  # noqa: F401


@pytest.fixture
def installer(packaged_release, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setitem(sys.modules, "release", release)
    spec = importlib.util.spec_from_file_location("installer", Path(__file__).parents[1] / "deploy/deploy.py")
    deploy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deploy)
    state, config = tmp_path / "state", tmp_path / "config"
    (state / "releases").mkdir(parents=True)
    config.mkdir()
    (config / "deployment.json").write_text(
        json.dumps(
            {
                "region": "us-east-1",
                "bucket": "test-bucket",
                "repository": "example/repo",
                "hostname": "amigo.example.org",
                "site_access": "private",
                "secret": "test-secret",
            }
        )
    )
    current = (
        "RELEASE_DIR=/previous\nAPP_IMAGE=example/repo@sha256:"
        + "a" * 64
        + "\nAMIGO_HOSTNAME=amigo.example.org\nSITE_ACCESS=private\n"
    )
    (state / "current.env").write_text(current)
    monkeypatch.setattr(deploy, "STATE", state)
    monkeypatch.setattr(deploy, "CONFIG", config)
    monkeypatch.setattr(deploy, "credentials", lambda cfg: None)
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path / "unused-docker-config"))
    commands = []

    def run(args, **kwargs):
        commands.append(args)
        if args[0] == "aws" and args[3:5] == ["s3", "cp"]:
            shutil.copyfile(packaged_release, args[6])
        return SimpleNamespace(stdout="test-token")

    monkeypatch.setattr(deploy, "run", run)
    return deploy, packaged_release, commands, current


def test_checksum_failure_never_stops_live_stack(installer, monkeypatch):
    deploy, _, commands, previous = installer
    monkeypatch.setattr(deploy, "compose", lambda *args, **kwargs: pytest.fail("Must not touch Docker"))
    with pytest.raises(ValueError, match="checksum"):
        deploy.install("releases/corrupt.tar.gz", "0" * 64)
    assert len(commands) == 1  # Only the download.
    assert (deploy.STATE / "current.env").read_text() == previous


def test_failed_readiness_restores_previous_release(installer, monkeypatch):
    deploy, archive, _, previous = installer
    calls = []

    def compose(env, *args, **kwargs):
        calls.append((env.name, args[0]))
        if env.name == "candidate.env" and args[0] == "up":
            raise subprocess.CalledProcessError(1, "compose up")

    monkeypatch.setattr(deploy, "compose", compose)
    with pytest.raises(subprocess.CalledProcessError):
        deploy.install("releases/test.tar.gz", release.sha256(archive))
    assert calls == [
        ("candidate.env", "pull"),
        ("current.env", "down"),
        ("candidate.env", "up"),
        ("candidate.env", "down"),
        ("current.env", "up"),
    ]
    assert (deploy.STATE / "current.env").read_text() == previous


def test_success_records_previous_after_count_verification(installer, monkeypatch):
    deploy, archive, commands, previous = installer
    calls = []

    def compose(env, *args, **kwargs):
        calls.append(args[0])
        if args[0] == "exec":
            values = dict(line.split("=", 1) for line in env.read_text().splitlines())
            manifest = json.loads((Path(values["RELEASE_DIR"]) / "release.json").read_text())
            collection = args[-1].split("collection:")[1].split("&")[0]
            return SimpleNamespace(
                stdout=json.dumps({"response": {"numFound": manifest["counts"][collection]}})
            )

    monkeypatch.setattr(deploy, "compose", compose)
    deploy.install("releases/test.tar.gz", release.sha256(archive))
    assert "exec" in calls
    assert (deploy.STATE / "previous.env").read_text() == previous
    assert (deploy.STATE / "current.env").read_text() != previous
    assert not (deploy.STATE / "candidate.env").exists()
    # The short-link query store persists outside releases, owned by the app user.
    assert (deploy.STATE / "queries").is_dir()
    assert ["chown", "10001:10001", str(deploy.STATE / "queries")] in commands


class Compose:
    """Stands in for ``docker compose``; ``failing`` maps (env file, command) to the error it raises."""

    def __init__(self, failing):
        self.failing, self.calls = failing, []

    def __call__(self, env, *args, **kwargs):
        assert env.is_file()
        self.calls.append((env.name, args[0]))
        if error := self.failing.get((env.name, args[0])):
            raise error


def failure(step):
    return subprocess.CalledProcessError(1, step)


@pytest.mark.parametrize(
    "failing,calls",
    [
        # Before the cutover: the live stack is not touched.
        ({("candidate.env", "pull"): failure("first")}, []),
        # Stopping the live release, or starting the new one.
        (
            {("current.env", "down"): failure("first")},
            [("current.env", "down"), ("candidate.env", "down"), ("current.env", "up")],
        ),
        (
            {("candidate.env", "up"): failure("first")},
            [
                ("current.env", "down"),
                ("candidate.env", "up"),
                ("candidate.env", "down"),
                ("current.env", "up"),
            ],
        ),
        # The failed release does not stop either: the previous one is still started.
        (
            {("candidate.env", "up"): failure("first"), ("candidate.env", "down"): failure("second")},
            [
                ("current.env", "down"),
                ("candidate.env", "up"),
                ("candidate.env", "down"),
                ("current.env", "up"),
            ],
        ),
    ],
)
def test_a_failed_install_restores_and_leaves_no_candidate(installer, monkeypatch, failing, calls, capsys):
    deploy, archive, _, previous = installer
    compose = Compose(failing)
    monkeypatch.setattr(deploy, "compose", compose)
    with pytest.raises(subprocess.CalledProcessError) as error:
        deploy.install("releases/test.tar.gz", release.sha256(archive))
    assert error.value.cmd == "first"
    assert compose.calls == [("candidate.env", "pull"), *calls]
    assert ("Previous release restored." in capsys.readouterr().out) == bool(calls)
    assert (deploy.STATE / "current.env").read_text() == previous
    assert not (deploy.STATE / "previous.env").exists()
    assert not (deploy.STATE / "candidate.env").exists()


def test_the_first_error_is_reported_when_restoring_fails_too(installer, monkeypatch, capsys):
    deploy, archive, _, _ = installer
    failing = {("candidate.env", "up"): failure("first"), ("current.env", "up"): failure("second")}
    monkeypatch.setattr(deploy, "compose", Compose(failing))
    with pytest.raises(subprocess.CalledProcessError) as error:
        deploy.install("releases/test.tar.gz", release.sha256(archive))
    assert error.value.cmd == "first"
    output = capsys.readouterr()
    assert "The site is down: could not start the release in" in output.err and "second" in output.err
    assert "restored" not in output.out
    assert not (deploy.STATE / "candidate.env").exists()


def test_interrupting_a_cutover_restores_the_previous_release(installer, monkeypatch):
    deploy, archive, _, _ = installer
    compose = Compose({("candidate.env", "up"): KeyboardInterrupt()})
    monkeypatch.setattr(deploy, "compose", compose)
    with pytest.raises(KeyboardInterrupt):
        deploy.install("releases/test.tar.gz", release.sha256(archive))
    assert compose.calls[-2:] == [("candidate.env", "down"), ("current.env", "up")]
    assert not (deploy.STATE / "candidate.env").exists()


def test_rollback_swaps_the_two_releases(installer, monkeypatch):
    deploy, _, _, current = installer
    earlier = current.replace("/previous", "/earlier")
    (deploy.STATE / "previous.env").write_text(earlier)
    (deploy.STATE / "candidate.env").write_text("left by an installer that was killed")
    compose = Compose({})
    monkeypatch.setattr(deploy, "compose", compose)
    deploy.rollback()
    assert compose.calls == [("current.env", "down"), ("previous.env", "up")]
    assert (deploy.STATE / "current.env").read_text() == earlier
    assert (deploy.STATE / "previous.env").read_text() == current
    assert not (deploy.STATE / "candidate.env").exists()


@pytest.mark.parametrize(
    "failing",
    [
        {("current.env", "down"): failure("first")},
        {("previous.env", "up"): failure("first")},
        {("previous.env", "up"): failure("first"), ("previous.env", "down"): failure("second")},
    ],
)
def test_a_failed_rollback_keeps_the_active_release(installer, monkeypatch, failing, capsys):
    deploy, _, _, current = installer
    earlier = current.replace("/previous", "/earlier")
    (deploy.STATE / "previous.env").write_text(earlier)
    compose = Compose(failing)
    monkeypatch.setattr(deploy, "compose", compose)
    with pytest.raises(subprocess.CalledProcessError) as error:
        deploy.rollback()
    assert error.value.cmd == "first"
    assert compose.calls[-2:] == [("previous.env", "down"), ("current.env", "up")]
    assert (deploy.STATE / "current.env").read_text() == current
    assert (deploy.STATE / "previous.env").read_text() == earlier
    assert "the release that was active is running again" in capsys.readouterr().out


def test_rollback_needs_a_previous_release(installer, monkeypatch):
    deploy, _, _, _ = installer
    monkeypatch.setattr(deploy, "compose", lambda *args, **kwargs: pytest.fail("Must not touch Docker"))
    with pytest.raises(ValueError, match="No previous successful deployment"):
        deploy.rollback()


@pytest.fixture
def chat_setup(installer, tmp_path, monkeypatch):
    """chat_setup.stage on a host whose absolute paths are under ``tmp_path / "host"``."""
    deploy = installer[0]
    monkeypatch.setitem(sys.modules, "deploy", deploy)
    monkeypatch.setattr(sys, "path", list(sys.path))  # stage() adds the host's installer directory.
    spec = importlib.util.spec_from_file_location(
        "chat_setup", Path(__file__).parents[1] / "deploy/chat_setup.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.os, "chown", lambda path, uid, gid: None)
    write, host = deploy.atomic_write, tmp_path / "host"

    def atomic_write(path, content, mode=0o600):
        if not path.is_relative_to(tmp_path):
            path = host / path.relative_to("/")
            path.parent.mkdir(parents=True, exist_ok=True)
        write(path, content, mode)

    monkeypatch.setattr(deploy, "atomic_write", atomic_write)
    (deploy.CONFIG / "access").mkdir()
    names = ("compose", "installer", "policy", "hosted")
    payload = {name: base64.b64encode(f"new {name}".encode()).decode() for name in names}
    return module, deploy, host, {**payload, "initialize_ledger": True}


def test_chat_is_staged_without_touching_the_release(chat_setup):
    module, deploy, host, payload = chat_setup
    before = json.loads((deploy.CONFIG / "deployment.json").read_text())
    current = (deploy.STATE / "current.env").read_text()
    module.stage(payload)
    assert (host / "opt/amigo3/compose.yaml").read_text() == "new compose"
    assert (host / "usr/local/lib/amigo3/deploy.py").read_text() == "new installer"
    assert (deploy.CONFIG / "access/chat-policy.json").read_text() == "new policy"
    assert (deploy.CONFIG / "access/hosted-chat.json").read_text() == "new hosted"
    assert json.loads((deploy.CONFIG / "deployment.json").read_text()) == {**before, "hosted_chat": True}
    assert (deploy.STATE / "current.env").read_text() == current
    # A second run keeps the ledger; a replacement host must have it restored first.
    ledger = deploy.STATE / "chat/spend.sqlite"
    with sqlite3.connect(ledger) as db:
        db.execute("INSERT INTO spend VALUES ('a', '2026-01-01', 1, 5, 1)")
    module.stage({**payload, "initialize_ledger": False})
    with sqlite3.connect(ledger) as db:
        assert db.execute("SELECT count(*) FROM spend").fetchone() == (1,)
    ledger.unlink()
    with pytest.raises(ValueError, match="Restore the existing spending ledger"):
        module.stage({**payload, "initialize_ledger": False})


def test_chat_can_be_staged_after_a_failed_install(chat_setup, installer, monkeypatch):
    module, deploy, host, payload = chat_setup
    monkeypatch.setattr(deploy, "compose", Compose({("candidate.env", "pull"): failure("pull")}))
    with pytest.raises(subprocess.CalledProcessError):
        deploy.install("releases/test.tar.gz", release.sha256(installer[1]))
    module.stage(payload)
    assert (host / "opt/amigo3/compose.yaml").exists()


def test_a_leftover_candidate_is_explained_without_a_rollback(chat_setup):
    module, deploy, host, payload = chat_setup
    candidate = deploy.STATE / "candidate.env"
    candidate.write_text("RELEASE_DIR=/gone\n")
    with pytest.raises(ValueError) as error:
        module.stage(payload)
    assert "delete that file" in str(error.value) and str(candidate) in str(error.value)
    assert "Do not use --rollback" in str(error.value)
    assert not host.exists()
    candidate.unlink()
    module.stage(payload)


def test_chat_is_not_staged_during_an_install(chat_setup):
    module, deploy, host, payload = chat_setup
    with (deploy.STATE / "deploy.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            module.stage(payload)
    assert not host.exists()
