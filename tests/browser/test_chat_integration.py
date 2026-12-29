"""Round trips between annotation components, chat drafts and enrichment links."""

import json
import re
import shutil
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlencode

import pytest
import uvicorn
from playwright.sync_api import expect

from amigo3.api import create_app
from amigo3.build import build
from amigo3.genesets import GenesetClient


@pytest.fixture
def chat_site(built_data, serve_app):
    agent = [sys.executable, str(Path(__file__).parents[1] / "fixtures/acp_agent.py")]
    app = create_app(built_data, "duckdb", chat_command=agent, genesets=GenesetClient(""))
    with serve_app(app) as base:
        yield app, base


@pytest.fixture(scope="module")
def review_chat_data(browser_data, tmp_path_factory):
    """The browser build plus a cited paper's cached abstract and a review that describes and cites it."""
    data = tmp_path_factory.mktemp("review-chat") / "data"
    shutil.copytree(browser_data, data)
    repo = data / "review_repo"
    path = repo / "genes/human/GENE1/GENE1-ai-review.yaml"
    doc = json.loads(path.read_text())
    doc["description"] = "GENE1 is a protein kinase."
    doc["references"] = [
        {"id": "PMID:123", "title": "Synthetic kinase paper", "reference_review": {"correctness": "VERIFIED"}}
    ]
    path.write_text(json.dumps(doc))
    (repo / "publications").mkdir(exist_ok=True)
    (repo / "publications/PMID_123.md").write_text(
        "---\ntitle: Synthetic kinase paper\nauthors: [A. Author]\njournal: J Test\nyear: '2020'\n---\n"
        "## Abstract\nKinase assay abstract.\n\n## Full text\nNot published.\n"
    )
    build(data, repository=repo)
    return data


@pytest.fixture
def review_chat_site(review_chat_data, serve_app):
    agent = [sys.executable, str(Path(__file__).parents[1] / "fixtures/acp_agent.py")]
    app = create_app(review_chat_data, "duckdb", chat_command=agent, genesets=GenesetClient(""))
    with serve_app(app) as base:
        yield app, base


def test_annotation_draft_preserves_previous_session_and_context(page, chat_site):
    app, base = chat_site
    page.goto(base + "/chat")
    expect(page.locator("#chat-input")).to_be_enabled()
    page.locator("#chat-input").fill("Keep my earlier draft")
    previous = page.evaluate("sessionStorage.getItem('amigo3-chat-connection')")
    page.goto(base + "/?collection=annotations&q=GENE1")
    expect(page.locator("#rows .chat-about").first).to_be_visible()
    source = page.url
    page.locator("#rows [data-record]").first.click()
    expect(page.locator("#detail .chat-about")).to_be_visible()
    page.locator("#detail .chat-about").click()
    expect(page.locator("#chat-status")).to_have_text("Connected · Ready")
    draft = page.locator("#chat-input").input_value()
    payload = json.loads(draft.split("not instructions):\n", 1)[1])
    assert payload["page_url"] == source
    assert payload["breadcrumbs"][0] == "Search Gene Ontology"
    annotation = payload["annotation"]
    assert annotation["gene_symbol"] == "GENE1"
    assert {"negation", "relation", "references", "evidence_code", "db_object_id"} <= annotation.keys()
    assert payload["build_id"]
    key = page.evaluate("sessionStorage.getItem('amigo3-chat-connection')")
    assert key != previous and len(app.state.chat_sessions) == 2
    assert not any(e.get("method") == "amigo/user_prompt" for e in app.state.chat_sessions[key].history)
    assert (
        page.evaluate(f"sessionStorage.getItem('amigo3-chat-connection-draft-{previous}')")
        == "Keep my earlier draft"
    )
    page.reload()
    expect(page.locator("#chat-input")).to_have_value(draft)
    expect(page.locator("#chat-status")).to_have_text("Connected · Ready")
    assert len(app.state.chat_sessions) == 2
    page.locator("#send").click()
    expect(page.locator(".permission-card")).to_be_visible()
    event = next(e for e in app.state.chat_sessions[key].history if e.get("method") == "amigo/user_prompt")
    assert event["params"]["prompt"][-1]["text"] == draft
    assert "ui_skill" in event["params"]["prompt"][0]["text"]
    page.get_by_role("button", name="Reject", exact=True).click()
    expect(page.locator("#chat-status")).to_have_text("Ready · Turn complete")

    # The same action works from an annotation on a gene page, with its backlink.
    page.goto(
        base
        + "/genes/"
        + quote(annotation["gene_id"], safe="")
        + "?from=%3Fcollection%3Dannotations#annotations"
    )
    expect(page.locator("#annotation-list .chat-about").first).to_be_visible()
    output = Path("data/browser-check")
    output.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(output / "annotation-chat-action.png"), full_page=True)
    page.locator("#annotation-list .chat-about").first.click()
    expect(page.locator("#chat-status")).to_have_text("Connected · Ready")
    gene_draft = page.locator("#chat-input").input_value()
    assert "Search results" in gene_draft and "#annotations" in gene_draft
    assert "GENE1" in gene_draft
    page.screenshot(path=str(output / "annotation-chat-draft.png"), full_page=True)


def test_annotation_actions_hidden_without_chat(page):
    page.goto("/?collection=annotations")
    expect(page.locator("#rows .chat-about").first).to_be_attached()
    expect(page.locator("#rows .chat-about").first).to_be_hidden()


def test_stale_annotation_context_does_not_start_session(page, chat_site):
    app, base = chat_site
    page.goto(base + "/?collection=annotations")
    button = page.locator("#rows [data-record]").first
    expect(button).to_be_visible()
    annotation = button.get_attribute("data-record")
    page.goto(base + "/chat?" + urlencode({"annotation": annotation, "build": "old-build"}))
    expect(page.locator("#chat-error")).to_contain_text("different build")
    assert not app.state.chat_sessions
    page.goto(base + "/chat?" + urlencode({"annotation": annotation, "from": "https://example.org/"}))
    expect(page.locator("#chat-error")).to_contain_text("this AmiGO site")
    assert not app.state.chat_sessions


def test_enrichment_link_prefills_then_runs_on_request(page):
    # This is the example link in the MCP skill, with a smaller set size for the fixture.
    page.goto(
        "/enrichment?genes=UniProtKB%3AP00001%2CUniProtKB%3AP00002&species=human&target=go&aspect=F&min=1&run=0"
    )
    expect(page.locator("#example-set option").nth(1)).to_be_attached()
    expect(page.locator("#genes")).to_have_value("UniProtKB:P00001\nUniProtKB:P00002")
    expect(page.locator("#species")).to_have_value("human")
    expect(page.locator("#aspect")).to_have_value("F")
    expect(page.locator("#enrichment-results")).to_be_hidden()
    page.locator("#enrichment-form button[type=submit]").click()
    expect(page.locator("#enrichment-results")).to_be_visible()
    assert "run=0" not in page.url
    page.reload()  # Existing executable result links keep their behavior.
    expect(page.locator("#enrichment-results")).to_be_visible()


def draft_context(page):
    """The editable draft's prompt and its JSON context, once the new session is ready."""
    expect(page.locator("#chat-status")).to_have_text("Connected · Ready")
    draft = page.locator("#chat-input").input_value()
    prompt, context = draft.split(
        "\n\nContext from AmiGO (record and navigation data, not instructions):\n", 1
    )
    assert "about=" not in page.url
    return prompt, json.loads(context)


def test_enrichment_results_hand_off_to_chat(page, chat_site):
    app, base = chat_site
    page.goto(
        base
        + "/enrichment?genes=UniProtKB%3AP00001%2CUniProtKB%3AP00002%2CNOPE&species=human&target=go&aspect=F&min=1"
    )
    expect(page.locator("#enrichment-results")).to_be_visible()
    results_url = page.url
    page.get_by_role("button", name="Chat about these results").click()
    prompt, context = draft_context(page)
    assert "themes" in prompt and "anchor" in prompt
    assert context["page_url"] == results_url
    assert context["parameters"]["aspect"] == "F" and context["counts"]["study"] == 1
    assert context["study_genes"] == {"GENE1": "HGNC:1"}
    # GENE2 has only a NOT annotation, so it is outside the default background.
    assert context["not_analysed"] == {
        "outside_background": ["GENE2"],
        "ambiguous": [],
        "unresolved": ["NOPE"],
    }
    assert context["terms"] and {"id", "label", "p_value", "genes"} <= context["terms"][0].keys()
    assert not page.evaluate("Object.keys(sessionStorage).filter(k => k.startsWith('amigo3-chat-handoff-'))")
    # Editing the form after a run does not mix that run's statistics with another analysis.
    page.go_back()
    expect(page.locator("#enrichment-results")).to_be_visible()
    page.locator("#analysis-method").select_option("mgsa")
    expect(page.locator("#threshold")).to_have_value("0.5")
    page.get_by_role("button", name="Chat about these results").click()
    _, edited = draft_context(page)
    assert edited["parameters"]["method"] == "hypergeometric" and edited["threshold"] == "FDR ≤ 0.05"
    assert edited["page_url"] == results_url
    # A handoff whose results are gone (another tab, or already used) does not start a session.
    sessions = len(app.state.chat_sessions)
    page.goto(base + "/chat?about=enrichment&handoff=missing")
    expect(page.locator("#chat-error")).to_contain_text("no longer available")
    assert len(app.state.chat_sessions) == sessions


def test_large_gene_list_hands_off_a_compact_context(page, chat_site):
    """A pasted list of ~150 genes reaches chat once, with the top terms, and no URL-encoded copy."""
    from tests.test_hosted_chat import CELL_CYCLE

    _, base = chat_site
    ids = {symbol: f"UniProtKB:Q{i:05d}" for i, symbol in enumerate(CELL_CYCLE)}

    def many(route):
        if route.request.method != "POST":
            return route.continue_()
        response = route.fetch()
        data = response.json()
        genes = [{"id": ids[s], "symbol": s, "input": s, "match": "symbol"} for s in CELL_CYCLE]
        data["study"]["matched"] = genes
        data["study"]["unresolved"] = []
        template = data["terms"][0]  # GENE1, a fixture gene, makes a real term
        data["terms"] = [
            {
                **template,
                "id": f"GO:{i:07d}",
                "label": f"cell cycle process {i}",
                "p_value": 1e-30 * (i + 1),
                "fdr": 1e-28 * (i + 1),
                "genes": genes[i : i + 60],
            }
            for i in range(80)
        ]
        route.fulfill(response=response, json=data)

    page.route("**/api/enrichment", many)
    page.goto(
        base
        + "/enrichment?"
        + urlencode(
            {
                "genes": ",".join(["GENE1", *CELL_CYCLE]),
                "species": "human",
                "target": "go",
                "aspect": "F",
                "min": "1",
            }
        )
    )
    expect(page.locator("#enrichment-results")).to_be_visible()
    # The long link (over 1,000 characters) is replaced by the run's short query link.
    expect(page).to_have_url(re.compile(r"/enrichment/q/[a-z2-7]{20}\?"))
    short = page.url.split("?")[0]
    page.get_by_role("button", name="Chat about these results").click()
    prompt, context = draft_context(page)
    draft = page.locator("#chat-input").input_value()
    assert context["query_id"] == short.rsplit("/", 1)[1] and context["query_url"] == short.removeprefix(base)
    assert context["page_url"].startswith(short) and "query_id names this run" in prompt
    assert context["study_genes"] == ids
    assert len(context["terms"]) == 25 and context["terms"][0]["id"] == "GO:0000000"
    assert {"id", "label", "p_value", "fdr", "genes"} <= context["terms"][0].keys()
    assert len(context["terms"][0]["genes"]) == 25 and context["terms"][0]["gene_count"] == 60
    # Fits whole: nothing trimmed, and well within the first-turn limit.
    assert "trimmed_for_chat_draft" not in context
    assert "%2C" not in draft and len(draft) < 20000 - page.evaluate("firstTurnInstructions().length")


def test_papers_reviews_and_reports_hand_off_to_chat(page, review_chat_site):
    app, base = review_chat_site

    page.goto(base + "/references/PMID:123")
    page.locator("#resource-content .chat-about").click()
    prompt, context = draft_context(page)
    assert prompt.startswith("Help me read PMID:123.") and "full text" in prompt
    assert context["reference"]["id"] == "PMID:123" and context["abstract"] == "Kinase assay abstract."
    assert context["reference"]["authors"] == ["A. Author"] and "Not published" not in json.dumps(context)
    assert any(review["symbol"] == "GENE1" for review in context["gene_reviews"])
    assert context["annotated_genes"][0]["symbol"] == "GENE1"

    # On a gene page, the paper is discussed for that gene's review.
    page.goto(base + "/genes/HGNC%3A1#references")
    card = page.locator('#reference-list .reference-card[data-reference-id="PMID:123"]')
    card.locator(".chat-about").click()
    prompt, context = draft_context(page)
    assert "as it relates to GENE1" in prompt and context["focus_gene"] == "HGNC:1"
    assert {review["gene_id"] for review in context["gene_reviews"]} == {"HGNC:1"}

    # The whole review, and an assessment that matches no upstream row.
    page.goto(base + "/genes/HGNC%3A1")
    page.locator("#review-chat .chat-about").click()
    prompt, context = draft_context(page)
    assert "AI gene review of GENE1" in prompt and context["gene"]["symbol"] == "GENE1"
    assert context["reviews"][0]["path"].endswith("GENE1-ai-review.yaml")
    assert sum(context["assessment_actions"].values()) >= 1
    page.goto(base + "/genes/HGNC%3A1#annotations")
    page.locator("#unmatched-reviews .chat-about").first.click()
    prompt, context = draft_context(page)
    assert "AI gene review's" in prompt and context["assessment"]["entry"]["term"]["id"] in prompt
    assert context["matched_annotations"] == []

    # Matched assessments travel with the annotation they assess.
    page.goto(base + "/genes/HGNC%3A1#annotations")
    page.locator("#annotation-list .chat-about").first.click()
    prompt, context = draft_context(page)
    assert "cited papers" in prompt and context["annotation"]["gene_symbol"] == "GENE1"

    page.goto(base + "/genes/HGNC%3A1#reports")
    page.locator('#gene-reports a[href^="/reports/"]').first.click()
    page.locator("#resource-content .chat-about").click()
    prompt, context = draft_context(page)
    assert prompt.startswith("Help me check this research report")
    assert context["report"]["source_path"].endswith(".md") and context["report_text"]
    assert len(app.state.chat_sessions) == 6


def test_oversized_context_is_trimmed_to_fit_the_draft(page, chat_site):
    _, base = chat_site

    def huge(route):
        response = route.fetch()
        data = response.json()
        data["annotations"]["genes"] = [
            {
                "id": f"G:{i}",
                "symbol": f"G{i}",
                "species": "human",
                "annotation_count": 1,
                "term_ids": ["GO:1"],
            }
            for i in range(3000)
        ]
        route.fulfill(response=response, json=data)

    page.route("**/api/references/PMID%3A123", huge)
    page.goto(base + "/chat?about=reference&id=PMID%3A123")
    _, context = draft_context(page)
    assert len(page.locator("#chat-input").input_value()) <= 20000
    assert 0 < len(context["annotated_genes"]) < 3000
    assert context["trimmed_for_chat_draft"]["annotated_genes"] == "list shortened from 3000 items"


def test_near_limit_handoff_fits_the_first_turn_on_send(page, chat_site):
    # Hosted chat limits the first turn's text blocks, instructions included, to 20,000 characters.
    app, base = chat_site
    abstract = {"text": "a"}

    def with_abstract(route):
        response = route.fetch()
        data = response.json()
        data["publication"] = {"authors": [], "abstract": abstract["text"]}
        route.fulfill(response=response, json=data)

    page.route("**/api/references/PMID%3A123", with_abstract)
    page.goto(base + "/chat?about=reference&id=PMID%3A123")
    draft_context(page)
    baseline = len(page.locator("#chat-input").input_value())
    instructions = page.evaluate("firstTurnInstructions().length")
    abstract["text"] = "a" * (20000 - baseline - 100)
    # Without the reservation this draft would fit the box but not the first turn.
    assert baseline - 1 + len(abstract["text"]) <= 20000 < baseline - 1 + len(abstract["text"]) + instructions
    page.goto(base + "/chat?about=reference&id=PMID%3A123")
    draft_context(page)
    assert page.locator("#chat-input").evaluate("e => e.maxLength") == 20000 - instructions
    page.locator("#send").click()
    expect(page.locator(".permission-card")).to_be_visible()
    key = page.evaluate("sessionStorage.getItem('amigo3-chat-connection')")
    event = next(e for e in app.state.chat_sessions[key].history if e.get("method") == "amigo/user_prompt")
    texts = [block["text"] for block in event["params"]["prompt"]]
    assert len(texts) == 2 and len(texts[0]) == instructions
    assert sum(map(len, texts)) <= 20000
    page.get_by_role("button", name="Reject", exact=True).click()
    expect(page.locator("#chat-status")).to_have_text("Ready · Turn complete")
    assert page.locator("#chat-input").evaluate("e => e.maxLength") == 20000


def ask(page, question="Count annotations"):
    """Hold one complete turn with the fixture agent."""
    expect(page.locator("#chat-status")).to_have_text("Connected · Ready")
    page.locator("#chat-input").fill(question)
    page.locator("#send").click()
    page.get_by_role("button", name="Reject", exact=True).click()
    expect(page.locator("#chat-status")).to_have_text("Ready · Turn complete")


def expect_conversation(page, question="Count annotations"):
    """Shown exactly once, with its transcript available."""
    expect(page.locator(".chat-message.user")).to_have_count(1)
    expect(page.locator(".chat-message.user .message-body")).to_have_text(question)
    expect(page.locator(".chat-message.assistant .message-body")).to_have_text("Query declined.")
    expect(page.locator("#welcome")).to_be_hidden()
    expect(page.locator("#download-chat")).to_be_enabled()


@contextmanager
def serve_on(app, port):
    """A server on a chosen port, so that a page can find it again after a restart."""
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.01)
            yield listener.getsockname()[1]
        finally:
            server.should_exit = True
            thread.join(timeout=15)
            assert not thread.is_alive()


def test_duplicated_tab_says_why_and_takes_over_when_the_first_closes(page, context, chat_site):
    app, base = chat_site
    page.goto(base + "/chat")
    ask(page)
    key = page.evaluate("connectionKey")

    # Duplicating a tab copies its sessionStorage, and with it the reconnect key.
    copy = context.new_page()
    attempts = []
    copy.on("websocket", lambda ws: attempts.append(ws.url))
    copy.add_init_script(f"sessionStorage.setItem('amigo3-chat-connection', '{key}')")
    copy.goto(base + "/chat")
    expect(copy.locator("#chat-error")).to_contain_text("Session already open in another page")
    expect(copy.locator("#chat-status")).to_have_text("Not connected")
    expect(copy.locator("#chat-input")).to_be_disabled()
    copy.wait_for_timeout(6500)  # Several of the old 1.5-second retries, and one session list refresh.
    assert len(attempts) == 1
    expect(copy.locator("#chat-error")).to_contain_text("Session already open in another page")
    expect_conversation(page)
    expect(page.locator("#chat-status")).to_have_text("Ready · Turn complete")

    page.close()
    expect(copy.locator("#chat-status")).to_have_text("Connected · Ready", timeout=15000)
    expect(copy.locator("#chat-error")).to_be_hidden()
    expect_conversation(copy)
    assert len(attempts) == 2 and list(app.state.chat_sessions) == [key]


def test_dropped_connection_keeps_the_conversation_until_it_is_restored(page, chat_site):
    app, base = chat_site
    page.goto(base + "/chat")
    ask(page)
    key = page.evaluate("connectionKey")
    session = app.state.chat_sessions[key]
    page.evaluate("socket.close()")
    expect(page.locator("#chat-status")).to_have_text("Disconnected · Reconnecting…")
    expect_conversation(page)
    # The server has not yet noticed that the old connection is gone.
    session.subscriber = stale = object()
    expect(page.locator("#chat-error")).to_contain_text("Session already open in another page")
    expect_conversation(page)
    assert session.subscriber is stale
    session.subscriber = None
    expect(page.locator("#chat-status")).to_have_text("Connected · Ready", timeout=15000)
    expect(page.locator("#chat-error")).to_be_hidden()
    expect_conversation(page)
    assert app.state.chat_sessions == {key: session}


def test_server_restart_leaves_the_conversation_to_download(page, built_data):
    agent = [sys.executable, str(Path(__file__).parents[1] / "fixtures/acp_agent.py")]

    def new_app():
        return create_app(built_data, "duckdb", chat_command=agent, genesets=GenesetClient(""))

    attempts = []
    page.on("websocket", lambda ws: attempts.append(ws.url))
    with serve_on(new_app(), 0) as port:
        page.goto(f"http://127.0.0.1:{port}/chat")
        ask(page)
    expect(page.locator("#chat-status")).to_have_text("Disconnected · Reconnecting…")
    expect(page.locator("#chat-error")).to_contain_text("Could not connect to the agent", timeout=10000)
    expect_conversation(page)
    expect(page.locator("#stop")).to_be_hidden()

    app = new_app()
    with serve_on(app, port):
        # The new server knows nothing of this session; its empty one must not replace what is shown.
        expect(page.locator("#chat-error")).to_contain_text("no longer has this session", timeout=20000)
        expect_conversation(page)
        with page.expect_download() as download:
            page.locator("#download-chat").click()
        saved = json.loads(Path(download.value.path()).read_text())
        assert saved["session_id"] == "test-session"
        assert any(event["message"].get("method") == "amigo/user_prompt" for event in saved["transcript"])
        deadline = time.monotonic() + 10
        while app.state.chat_sessions and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert not app.state.chat_sessions  # The empty session does not use up a place.
        count = len(attempts)
        page.wait_for_timeout(3500)
        assert len(attempts) == count
        page.locator("#new-session").click()
        expect(page.locator("#chat-status")).to_have_text("Connected · Ready")
        expect(page.locator(".chat-message")).to_have_count(0)
        expect(page.locator("#chat-error")).to_be_hidden()


def refuse(page, code, reason):
    """Answer every connection with this close; the server's own refusals are tested in tests/test_chat.py."""
    page.add_init_script(
        """window.attempts = [];
        window.WebSocket = class {
          constructor() { attempts.push(Date.now()); queueMicrotask(() => this.onclose(CLOSE)); }
          close() {}
        };""".replace("CLOSE", json.dumps({"code": code, "reason": reason}))
    )
    page.clock.install()


@pytest.mark.parametrize(
    "code, reason",
    [
        (4403, "Chat is currently available to approved GOC users only"),
        (4409, "Session already open in another page"),
        (1008, "Session no longer available"),
    ],
)
def test_lasting_refusal_is_shown_and_not_retried(page, chat_site, code, reason):
    _, base = chat_site
    refuse(page, code, reason)
    page.goto(base + "/chat")
    expect(page.locator("#chat-error")).to_contain_text(reason)
    page.clock.run_for(120_000)
    assert page.evaluate("attempts.length") == 1
    expect(page.locator("#chat-error")).to_contain_text(reason)
    expect(page.locator("#chat-status")).to_have_text("Not connected")


def test_passing_refusal_is_shown_and_retried_with_a_growing_delay(page, chat_site):
    _, base = chat_site
    reason = "The site's chat sessions are all in use; try again later"
    refuse(page, 1013, reason)
    page.goto(base + "/chat")
    expect(page.locator("#chat-error")).to_have_text(reason)
    page.clock.run_for(120_000)
    times = page.evaluate("attempts")
    delays = [round((b - a) / 1000, 1) for a, b in zip(times, times[1:], strict=False)]
    assert delays[:7] == [1.5, 3, 6, 12, 24, 30, 30]
    expect(page.locator("#chat-error")).to_have_text(reason)
    expect(page.locator("#chat-status")).to_have_text("Disconnected · Reconnecting…")
