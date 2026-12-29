import hashlib
import shutil

from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.build import build
from amigo3.reports import attachments, render_markdown, split_report


def test_reports_search_relationships_and_frozen_downloads(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        query = {
            "collection": "reports",
            "search": "distinctiveflavorkinase",
            "facets": {"provider": {"field": "provider"}},
        }
        found = client.post("/api/query", json=query).json()
        assert found["total"] == 1
        assert found["facets"]["provider"]["buckets"] == [{"value": "openscientist", "count": 1}]
        report = found["hits"][0]
        assert "search_text" not in report
        assert report["gene_ids"] == ["HGNC:1"]
        assert report["artifact_count"] == 1
        detail = client.get("/api/reports/" + report["id"]).json()
        assert "<table>" in detail["html"]
        assert "<script>" not in detail["html"]
        assert 'href="javascript:' not in detail["html"]
        assert "<img" not in detail["html"]
        assert "Prompt-only-token" in detail["prompt"]
        assert "Prompt-only-token" not in detail["html"]
        assert not client.post("/api/query", json={**query, "search": "Prompt-only-token"}).json()["total"]
        assert len(detail["toc"]) == 1
        assert detail["genes"] == [{"id": "HGNC:1", "label": "GENE1"}]
        assert len(detail["files"]) == 3  # CSV, missing PDF, citation sidecar; no traversal
        csv = next(f for f in detail["files"] if f["filename"] == "evidence.csv")
        response = client.get(csv["url"])
        assert hashlib.sha256(response.content).hexdigest() == csv["sha256"]
        assert response.headers["content-disposition"].startswith("attachment;")
        (built_data / "review_repo/genes/human/GENE1/evidence.csv").write_text("Changed upstream")
        assert client.get(csv["url"]).content == response.content
        original = client.get(detail["source"]["url"])
        assert hashlib.sha256(original.content).hexdigest() == detail["source"]["sha256"]
        assert client.get("/api/report-assets/" + "f" * 64).status_code == 404
        assert client.get("/api/reports/REPORT:missing").status_code == 404
        assert client.get("/reports/" + report["id"]).status_code == 200
        assert client.get("/api/genes/HGNC:1").json()["related"]["reports"]["total"] == 2
        assert client.get("/api/resources/modules/MODULE:test").json()["related"]["reports"]["total"] == 1
        assert client.post("/api/query", json={"collection": "reports"}).json()["total"] == 3


def test_report_formats_and_local_artifact_boundary(tmp_path):
    path = tmp_path / "report.md"
    path.write_text("hello")
    (tmp_path / "image.png").write_bytes(b"png")
    (tmp_path / "outside").symlink_to("/etc/hosts")
    assets = attachments(
        path, {"artifacts": [{"path": "../outside"}, {"path": "outside"}]}, "![figure](image.png)"
    )
    assert assets == [("image.png", "attachment", tmp_path / "image.png")]
    metadata, body, prompt = split_report(
        "---\r\nprovider: openscientist\r\n---\r\n## Question\r\nA prompt\r\n## Output\r\n# Answer"
    )
    assert metadata == {"provider": "openscientist"}
    assert body == "# Answer" and "A prompt" in prompt
    assert split_report("# Plain report")[1:] == ("# Plain report", "")
    html, _ = render_markdown(
        "![figure](image.png)",
        [
            {
                "path": "image.png",
                "available": True,
                "media_type": "image/png",
                "url": "/api/report-assets/test",
            }
        ],
    )
    assert 'src="/api/report-assets/test"' in html


def test_echoed_prompt_separated_from_report():
    _, body, prompt = split_report(
        "## Question\nOriginal question\n## Output\nQuestion: repeated context\n# Gene Research for Functional Annotation\nInstructions\n## Research report: Pol5\nFindings"
    )
    assert body.startswith("## Research report: Pol5")
    assert "Instructions" in prompt and "Original question" in prompt


def test_report_links_that_cannot_be_files_are_not_followed(tmp_path):
    path = tmp_path / "report.md"
    path.write_text("hello")
    (tmp_path / "a.csv").write_text("a")
    body = "[web](https://[doi.org/10.1/x) [null](a%00.csv) [long](" + "A" * 300 + ") [a](a.csv)"
    found = {name: target for name, _, target in attachments(path, {}, body)}
    assert found == {"a.csv": tmp_path / "a.csv", "A" * 300: None}
    html, _ = render_markdown(body, [])
    assert ">web</a>" in html and "https://[doi.org" not in html


def test_links_with_spaces_and_non_ascii_names_reach_their_files(built_data, tmp_path):
    """Percent-encoded, bracketed and non-ASCII targets resolve on report and project pages alike,
    and a malformed target in either does not stop the build."""
    data = tmp_path / "data"
    shutil.copytree(built_data, data)
    repository = data / "review_repo"
    links = (
        "\n\n[one](FILES/my%20report.html) [two](<FILES/other report.html>) [three](FILES/données.csv)"
        " [four](FILES/50%25.csv) [bad](https://[doi.org/10.1/x)\n\n![plot](FILES/a%20plot.png)\n"
    )
    names = ("my report.html", "other report.html", "données.csv", "50%.csv", "a plot.png")
    report = repository / "genes/human/GENE1/GENE1-deep-research-openscientist.md"
    project = repository / "projects/OTHER.md"
    for page in (report, project):
        page.write_text(page.read_text() + links)
        (page.parent / "FILES").mkdir()
        for name in names:
            (page.parent / "FILES" / name).write_text(f"{page.stem} {name}")
    (repository / "projects/My notes.md").write_text(
        "---\nmanifest:\n  data:\n    - href: https://[example.org/data\n---\n[other](OTHER.md)\n"
    )
    project.write_text(project.read_text() + "[notes](My%20notes.md)\n")
    build(data, repository / "genes", repository)
    with TestClient(create_app(data, "duckdb")) as client:
        reports = client.post("/api/query", json={"collection": "reports", "search": report.name}).json()
        pages = {"reports/" + reports["hits"][0]["id"]: report.stem, "projects/PROJECT:OTHER": project.stem}
        for url, stem in pages.items():
            html = client.get("/api/" + url).json()["html"]
            for label, name in zip(("one", "two", "three", "four"), names, strict=False):
                asset = hashlib.sha256(f"{stem} {name}".encode()).hexdigest()
                assert f'<a href="/api/report-assets/{asset}">{label}</a>' in html, (stem, name)
            image = hashlib.sha256(f"{stem} a plot.png".encode()).hexdigest()
            assert f'<img src="/api/report-assets/{image}"' in html, stem
        assert '<a href="/projects/PROJECT%3AMy%20notes">notes</a>' in html
