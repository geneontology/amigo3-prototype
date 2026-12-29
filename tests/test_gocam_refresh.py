import json
import runpy
from pathlib import Path

import httpx
import pytest

refresh = runpy.run_path(str(Path(__file__).parents[1] / "scripts/refresh_gocams.py"))["refresh"]


def cached(tmp_path, identifier):
    path = tmp_path / "gocams" / identifier / f"{identifier}-src.yaml"
    path.parent.mkdir(parents=True)
    model = {"id": f"gomodel:{identifier}", "date_modified": "2026-06-13", "activities": [{"id": "a"}]}
    path.write_text(json.dumps(model))
    return path, model


def test_refresh_uses_content_even_when_date_is_unchanged(tmp_path, monkeypatch):
    path, model = cached(tmp_path, "test")
    before = path.read_bytes()
    model["activities"].append({"id": "b"})
    monkeypatch.setattr(
        httpx, "get", lambda *a, **k: httpx.Response(200, json=model, request=httpx.Request("GET", a[0]))
    )
    preview = refresh(tmp_path, ["gomodel:test"])
    assert preview["models"][0]["changed"]
    assert path.read_bytes() == before
    report = refresh(tmp_path, ["test"], apply=True)
    assert report["models"][0]["before_sha256"] != report["models"][0]["after_sha256"]
    assert json.loads(path.read_text()) == model
    assert not refresh(tmp_path, ["test"])["models"][0]["changed"]


def test_bad_download_leaves_all_selected_models_unchanged(tmp_path, monkeypatch):
    first, model = cached(tmp_path, "first")
    second, _ = cached(tmp_path, "second")
    before = first.read_bytes(), second.read_bytes()
    monkeypatch.setattr(
        httpx, "get", lambda *a, **k: httpx.Response(200, json=model, request=httpx.Request("GET", a[0]))
    )
    with pytest.raises(ValueError, match="Wrong model"):
        refresh(tmp_path, ["first", "second"], apply=True)
    assert (first.read_bytes(), second.read_bytes()) == before
