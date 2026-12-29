"""QuickGO exports must be complete, formatted GAF snapshots, including on refresh."""

import json

import httpx
import pytest
import yaml

from amigo3.sources import fetch


@pytest.fixture
def quickgo(tmp_path, monkeypatch):
    config = tmp_path / "sources.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "species": {"test": {"taxon": "NCBITaxon:1"}},
                "sources": [
                    {
                        "id": "test_gaf",
                        "kind": "quickgo_gaf",
                        "species": "test",
                        "url": "https://quickgo.test/annotation/downloadSearch?taxonId=1&taxonUsage=exact&downloadLimit=2",
                    }
                ],
            }
        )
    )
    state = {"count": 1, "body": "!gaf-version: 2.2\n!source: test\nrow\n", "requests": []}

    def respond(request):
        state["requests"].append(request)
        if request.url.host == "rest.uniprot.org":
            return httpx.Response(200, json={"results": []})
        if request.url.path.endswith("/search"):
            assert request.url.params["taxonId"] == "1"
            assert request.url.params["taxonUsage"] == "exact"
            assert "downloadLimit" not in request.url.params
            return httpx.Response(200, json={"numberOfHits": state["count"]})
        assert request.headers["accept"] == "text/gaf"
        return httpx.Response(200, text=state["body"])

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        monkeypatch.setattr(httpx, "stream", client.stream)
        yield config, tmp_path / "data", state


def test_quickgo_export_is_counted_and_cached(quickgo):
    config, data, state = quickgo
    manifest = fetch(config, data)
    assert manifest["test_gaf"]["kind"] == "gaf"
    assert manifest["test_gaf"]["annotation_count"] == 1
    count = len(state["requests"])
    assert fetch(config, data) == manifest
    assert len(state["requests"]) == count


@pytest.mark.parametrize("count", [0, 3])
def test_quickgo_empty_or_over_limit_fails_before_export(quickgo, count):
    config, data, state = quickgo
    state["count"] = count
    with pytest.raises(ValueError, match="Split the source query"):
        fetch(config, data)
    assert not any(r.url.path.endswith("downloadSearch") for r in state["requests"])
    assert not (data / "sources.json").exists()


@pytest.mark.parametrize("body", ["!gaf-version: 2.2\n", "<html>error</html>\n"])
def test_quickgo_incomplete_refresh_preserves_previous_manifest(quickgo, body):
    config, data, state = quickgo
    previous = fetch(config, data)
    state["body"] = body
    with pytest.raises(ValueError, match="QuickGO"):
        fetch(config, data, refresh=True)
    assert json.loads((data / "sources.json").read_text()) == previous
    assert not list((data / "raw").glob("*.download"))


def test_quickgo_does_not_reuse_a_plain_download_at_same_url(quickgo):
    config, data, state = quickgo
    previous = fetch(config, data)
    del previous["test_gaf"]["quickgo"]
    (data / "sources.json").write_text(json.dumps(previous))
    before = len(state["requests"])
    fetch(config, data)
    assert len(state["requests"]) == before + 2
