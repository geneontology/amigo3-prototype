"""Retention keeps current, published and newest builds; nothing is deleted without --apply."""

import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest

from amigo3.cli import main
from amigo3.prune import prune


@pytest.fixture
def data(tmp_path):
    builds = tmp_path / "builds"
    for name, created in [
        ("old", "2026-01"),
        ("published", "2026-02"),
        ("mid", "2026-03"),
        ("new", "2026-04"),
    ]:
        (builds / name).mkdir(parents=True)
        (builds / name / "manifest.json").write_text(json.dumps({"created_at": created}))
        (builds / name / "integration.duckdb").write_bytes(b"x" * 100)
    for name, age in [("stale.building", 7200), ("running.building", 0)]:
        (builds / name).mkdir()
        os.utime(builds / name, (time.time() - age, time.time() - age))
    (tmp_path / "current.json").write_text(json.dumps({"build_id": "new"}))
    (tmp_path / "published.json").write_text(json.dumps({"build_id": "published"}))
    return tmp_path


def remaining(data):
    return sorted(p.name for p in (data / "builds").iterdir())


def test_dry_run_reports_without_deleting(data):
    result = prune(data, None, keep=1)
    assert result["keep"] == ["new", "published"]
    assert result["builds"] == ["mid", "old"]
    assert result["partial"] == ["stale.building"]
    assert result["bytes"] == sum(
        f.stat().st_size for b in ("mid", "old") for f in (data / "builds" / b).iterdir()
    )
    assert len(remaining(data)) == 6


def test_apply_keeps_protected_newest_and_running_builds(data):
    prune(data, None, keep=2, apply=True)
    assert remaining(data) == ["mid", "new", "published", "running.building"]


@pytest.mark.parametrize("apply, left", [(False, 6), (True, 3)])
def test_cli(data, monkeypatch, capsys, apply, left):
    argv = ["amigo3", "--data", str(data), "prune", "--keep", "1", "--no-solr"] + (
        ["--apply"] if apply else []
    )
    monkeypatch.setattr(sys, "argv", argv)
    main()
    out = capsys.readouterr().out
    assert "Keeping builds: new, published" in out
    assert ("Deleted" if apply else "Would delete") + " 2 builds, 1 partial builds" in out
    assert len(remaining(data)) == left


def test_partial_with_manifest_is_not_a_complete_build(data):
    """A build writes manifest.json before its rename, so a .building directory can hold one."""
    for name, created in [("stale.building", "2026-05"), ("running.building", "2026-06")]:
        path = data / "builds" / name
        mtime = path.stat().st_mtime
        (path / "manifest.json").write_text(json.dumps({"created_at": created}))
        for changed in (path / "manifest.json", path):
            os.utime(changed, (mtime, mtime))
    result = prune(data, None, keep=1)
    assert result["keep"] == ["new", "published"]
    assert result["builds"] == ["mid", "old"]
    assert result["partial"] == ["stale.building"]
    prune(data, None, keep=2, apply=True)
    assert remaining(data) == ["mid", "new", "published", "running.building"]


def test_partial_is_kept_while_a_file_inside_it_is_written(data):
    """Writing to an existing file does not change the mtime of the directory that holds it."""
    path = data / "builds" / "stale.building"
    (path / "reports").mkdir()
    (path / "reports/page.html").write_text("")
    hours_ago = time.time() - 7200
    for old in (path / "reports/page.html", path / "reports", path):
        os.utime(old, (hours_ago, hours_ago))
    assert prune(data, None)["partial"] == ["stale.building"]
    with (path / "reports/page.html").open("a") as stream:
        stream.write("still building")
    assert path.stat().st_mtime < time.time() - 7000
    assert prune(data, None)["partial"] == []


def test_partial_changing_during_the_check_is_kept(data, monkeypatch):
    """A running build removes its temporary files, so one may vanish between listing and stat."""
    listed = Path.rglob
    monkeypatch.setattr(Path, "rglob", lambda path, pattern: [*listed(path, pattern), path / "vanished"])
    assert prune(data, None)["partial"] == []


def test_negative_keep_is_rejected(data, monkeypatch, capsys):
    with pytest.raises(ValueError, match="negative"):
        prune(data, None, keep=-1, apply=True)
    monkeypatch.setattr(sys, "argv", ["amigo3", "--data", str(data), "prune", "--keep", "-1", "--no-solr"])
    with pytest.raises(SystemExit):
        main()
    assert "--keep" in capsys.readouterr().err
    assert len(remaining(data)) == 6


def fake_solr(monkeypatch, names, failing=()):
    """Serve core status and unload requests; returns the cores still loaded and the names in ``failing``."""
    status = {n: {"index": {"sizeInBytes": 10}} for n in names}
    failing = set(failing)

    def get(url, params, timeout):
        request = httpx.Request("GET", url)
        if params["action"] == "STATUS":
            return httpx.Response(200, json={"status": status}, request=request)
        if params["core"] in failing:
            return httpx.Response(500, request=request)
        del status[params["core"]]
        return httpx.Response(200, request=request)

    monkeypatch.setattr("amigo3.prune.httpx.get", get)
    return status, failing


def test_only_cores_of_deleted_builds_are_removed(data, monkeypatch):
    """Worktrees share one Solr: a core with no build in this data directory is someone else's."""
    loaded, _ = fake_solr(monkeypatch, ["amigo3_old", "amigo3_new", "amigo3_other", "unrelated"])
    result = prune(data, "http://solr", keep=1, apply=True)
    assert result["cores"] == ["amigo3_old"]
    assert set(loaded) == {"amigo3_new", "amigo3_other", "unrelated"}


def test_core_that_could_not_be_unloaded_is_pruned_on_retry(data, monkeypatch):
    """A core is only found through its build, so the build must outlive a failed unload."""
    loaded, failing = fake_solr(monkeypatch, ["amigo3_mid", "amigo3_old"], failing=["amigo3_old"])
    with pytest.raises(httpx.HTTPStatusError):
        prune(data, "http://solr", keep=1, apply=True)
    assert "old" in remaining(data)
    failing.clear()
    prune(data, "http://solr", keep=1, apply=True)
    assert not loaded
    assert remaining(data) == ["new", "published", "running.building"]
