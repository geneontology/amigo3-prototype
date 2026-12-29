"""Hosted boundaries and provider accounting; no real model calls."""

import asyncio
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor

import duckdb
import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from amigo3.api import create_app
from amigo3.auth import AuthConfig
from amigo3.catalog import Catalog
from amigo3.chat_access import BudgetExceeded, BudgetLedger, ChatPolicy
from amigo3.hosted_chat import HostedConfig, HostedRunner
from tests.test_auth import github, sign_in

ORIGIN = "https://amigo.example.org"


@pytest.fixture
def hosted(built_data, tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    path.write_text(
        ChatPolicy(member_ids=[1], member_daily_cents=500, site_daily_cents=5000).model_dump_json()
    )
    ledger = tmp_path / "spend.sqlite"
    BudgetLedger(ledger)
    config = HostedConfig(ledger=ledger)
    config_path = tmp_path / "hosted.json"
    config_path.write_text(config.model_dump_json())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("AMIGO3_HOSTED_CHAT_CONFIG", str(config_path))
    return config, path, Catalog(built_data)


def test_tools_and_usage_are_bounded(hosted):
    config, path, catalog = hosted
    requests, events = [], []

    def provider(request):
        requests.append(request)
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, json={"input_tokens": 100})
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "Hello"}],
                "usage": {"input_tokens": 100, "output_tokens": 10},
            },
        )

    async def run():
        async def emit(message):
            events.append(message)

        runner = HostedRunner(
            config,
            catalog,
            path,
            1,
            emit,
            client=httpx.AsyncClient(
                base_url="https://api.anthropic.com", transport=httpx.MockTransport(provider)
            ),
        )
        result = await runner.model_call([{"role": "user", "content": "Hi"}])
        assert result["content"][0]["text"] == "Hello"
        assert runner.ledger.usage(1)["used_or_reserved_usd"] == "0.000300"
        assert (await runner.run_tool("query_sql", {"sql": "SELECT 42"}))["rows"] == [[42]]
        for name, args in [
            ("shell", {"command": "id"}),
            ("query_sql", {"sql": "SELECT * FROM read_csv('/etc/passwd')"}),
            ("query_sql", {"sql": "DELETE FROM genes"}),
            ("build_manifest", {"path": "/etc/passwd"}),
        ]:
            with pytest.raises((ValueError, duckdb.Error)):
                await runner.run_tool(name, args)
        assert len(requests) == 2
        path.write_text(
            ChatPolicy(member_ids=[], member_daily_cents=500, site_daily_cents=5000).model_dump_json()
        )
        with pytest.raises(BudgetExceeded):
            await runner.model_call([{"role": "user", "content": "Hi"}])
        assert len(requests) == 2
        await runner.close()

    asyncio.run(run())


def test_ambiguous_failure_retains_reservation(hosted):
    config, path, catalog = hosted

    def provider(request):
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, json={"input_tokens": 100})
        raise httpx.ReadTimeout("network timeout")

    async def run():
        async def emit(message):
            pass

        runner = HostedRunner(
            config,
            catalog,
            path,
            1,
            emit,
            client=httpx.AsyncClient(
                base_url="https://api.anthropic.com", transport=httpx.MockTransport(provider)
            ),
        )
        with pytest.raises(httpx.ReadTimeout):
            await runner.model_call([{"role": "user", "content": "Hi"}])
        assert float(runner.ledger.usage(1)["used_or_reserved_usd"]) > 0.04
        await runner.close()

    asyncio.run(run())


def test_large_build_signature_does_not_hide_provenance(hosted, monkeypatch):
    config, path, catalog = hosted

    async def run():
        async def emit(message):
            pass

        runner = HostedRunner(config, catalog, path, 1, emit)
        manifest = runner.tools.manifest()
        manifest["signature"] = {"files": "x" * 4_700_000}
        monkeypatch.setattr(runner.tools, "manifest", lambda: manifest)
        result = await runner.run_tool("build_manifest", {})
        assert result["build_id"] == catalog.build_id
        assert result["sources"] == manifest["sources"]
        assert result["counts"] == manifest["counts"]
        assert "signature" in result["omitted_fields"]
        assert len(json.dumps(result).encode()) < 110_000
        await runner.close()

    asyncio.run(run())


def test_immediate_cancel_finishes_prompt(hosted):
    config, path, catalog = hosted
    events = []

    async def run():
        async def emit(message):
            events.append(message)

        runner = HostedRunner(config, catalog, path, 1, emit)
        await runner.handle(
            {"method": "session/prompt", "id": 1, "params": {"prompt": [{"type": "text", "text": "Hi"}]}}
        )
        await runner.handle({"method": "session/cancel"})
        assert events == [{"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "cancelled"}}]
        await runner.close()

    asyncio.run(run())


def test_remote_oauth_chat_and_tool_roundtrip(hosted, built_data, monkeypatch):
    config, path, catalog = hosted
    calls = []

    def provider(request):
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, json={"input_tokens": 100})
        body = json.loads(request.content)
        calls.append(body)
        content = (
            [{"type": "tool_use", "id": "q1", "name": "query_sql", "input": {"sql": "SELECT 42 AS answer"}}]
            if len(calls) == 1
            else [{"type": "text", "text": "The answer is 42."}]
        )
        return httpx.Response(
            200, json={"content": content, "usage": {"input_tokens": 100, "output_tokens": 10}}
        )

    original = HostedRunner.__init__

    def initialize(self, *args, **kwargs):
        original(
            self,
            *args,
            **kwargs,
            client=httpx.AsyncClient(
                base_url="https://api.anthropic.com", transport=httpx.MockTransport(provider)
            ),
        )

    monkeypatch.setattr(HostedRunner, "__init__", initialize)
    app = create_app(
        built_data, "duckdb", auth_config=AuthConfig("id", "secret", ORIGIN, chat_policy_file=path)
    )
    app.state.auth.transport = httpx.MockTransport(github)
    with TestClient(app, base_url=ORIGIN, client=("198.51.100.2", 1234), follow_redirects=False) as client:
        assert sign_in(client).status_code == 303
        assert client.get("/api/chat/config").json()["enabled"]
        assert client.get("/api/chat/sessions").status_code == 200
        assert client.put("/api/chat/permissions", json={"mode": "allow"}).status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "wss://amigo.example.org/api/chat/acp?connection=" + "a" * 32,
                headers={"origin": "https://evil.example"},
            ):
                pass
        with client.websocket_connect(
            "wss://amigo.example.org/api/chat/acp?connection=" + "a" * 32, headers={"origin": ORIGIN}
        ) as socket:
            socket.receive_json()
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert socket.receive_json()["result"]["protocolVersion"] == 1
            socket.send_json({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {}})
            sid = socket.receive_json()["result"]["sessionId"]
            socket.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "What is 42?"}]},
                }
            )
            seen = []
            while True:
                event = socket.receive_json()
                seen.append(event)
                if event.get("id") == 3:
                    assert event["result"]["stopReason"] == "end_turn"
                    break
            assert any(
                e.get("params", {}).get("update", {}).get("rawOutput", {}).get("rows") == [[42]] for e in seen
            )
            assert len(calls) == 2
            assert app.state.chat_sessions["a" * 32].process is None
        client.cookies.clear()
        assert sign_in(client, "bob").status_code == 303
        assert client.get("/api/chat/sessions").status_code == 403
        assert not client.get("/api/chat/config").json()["enabled"]


def test_missing_ledger_refuses_startup(hosted, built_data):
    config, path, _ = hosted
    config.ledger.unlink()
    with pytest.raises(ValueError, match="ledger"):
        create_app(
            built_data, "duckdb", auth_config=AuthConfig("id", "secret", ORIGIN, chat_policy_file=path)
        )


# About 150 human cell-cycle genes, as pasted into enrichment in the original report.
CELL_CYCLE = (
    "ABL1 NPR2 AMD1 ARID4A ATF5 ATRX AURKA AURKB BARD1 BCL3 BIRC5 BRCA2 BUB1 BUB3 CASP8AP2 CBX1 "
    "CCNA2 CCNB2 CCND1 CCNF CCNT1 CDC20 CDC25A CDC25B CDC27 CDC45 CDC6 CDC7 CDK1 CDK4 CDKN1B CDKN2C "
    "CDKN3 CENPA CENPE CENPF CHAF1A CHEK1 CHMP1A CKS1B CKS2 CTCF CUL1 CUL3 CUL4A CUL5 DBF4 DDX39A DKC1 "
    "DMD DR1 DTYMK E2F1 E2F2 E2F3 E2F4 EFNA5 EGF ESPL1 EWSR1 EXO1 EZH2 FANCC FBXO5 FOXN3 G3BP1 GINS2 "
    "GSPT1 H2AX H2AZ1 H2AZ2 H2BC12 HIF1A HIRA HMGA1 HMGB3 HMGN2 HMMR HNRNPD HNRNPU HOXC10 HSPA8 HUS1 "
    "ILF3 INCENP JPT1 KATNA1 KIF11 KIF15 KIF20B KIF22 KIF23 KIF2C KIF4A KIF5B KMT5A KNL1 KPNA2 KPNB1 "
    "LBR LIG3 LMNB1 MAD2L1 MAP3K20 MAPK14 MARCKS MCM2 MCM3 MCM5 MCM6 MCM7 MEIS1 MEIS2 MKI67 MNAT1 "
    "MT2A MTF2 MYBL2 MYC NASP NCL NDC80 NEK2 NOLC1 NOTCH2 NSD2 NUMA1 NUP50 NUP98 NUSAP1 ODC1 ORC5 "
    "PAFAH1B1 PBK PDS5B PLK1 PLK4 PML POLA1 POLE POLQ PRC1 PRIM2 PTTG1 RAD21 RAD51 RAN RBL1 RPA2"
).split()


def first_turn(genes):
    """The enrichment handoff's first turn: instructions, then a compact JSON context."""
    context = {
        "build_id": "d9d451b1a98225f7",
        "page_url": "https://amigo.example.org/enrichment",
        "study_genes": {symbol: f"UniProtKB:P{i:05d}" for i, symbol in enumerate(genes)},
        "terms": [
            {
                "id": f"GO:{i:07d}",
                "label": f"cell cycle process {i}",
                "p_value": 1e-20,
                "fdr": 1e-18,
                "genes": genes[i : i + 25],
            }
            for i in range(25)
        ],
    }
    text = "Help me interpret these gene set enrichment results.\n\nContext:\n" + json.dumps(context)
    assert len(text) <= 20000
    return [{"type": "text", "text": text}]


def bulky_turn(hosted, decide, count=lambda body: len(json.dumps(body)) // 3):
    """Run one prompt against a fake provider; ``decide(body)`` returns the response content."""
    config, path, catalog = hosted
    events, bodies = [], []

    def provider(request):
        body = json.loads(request.content)
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, json={"input_tokens": count(body)})
        bodies.append(body)
        tokens = count(body)
        assert tokens <= config.max_input_tokens
        return httpx.Response(
            200, json={"content": decide(body), "usage": {"input_tokens": tokens, "output_tokens": 50}}
        )

    async def run():
        async def emit(message):
            events.append(message)

        runner = HostedRunner(
            config,
            catalog,
            path,
            1,
            emit,
            client=httpx.AsyncClient(
                base_url="https://api.anthropic.com", transport=httpx.MockTransport(provider)
            ),
        )
        await runner.prompt(1, first_turn(CELL_CYCLE))
        await runner.close()
        return runner

    runner = asyncio.run(run())
    return runner, bodies, next(e for e in events if e.get("id") == 1)


# About 100KB: the largest result query_sql returns, and more than a 32k-token budget holds.
BROAD_QUERY = {
    "type": "tool_use",
    "id": "q",
    "name": "query_sql",
    "input": {"sql": "SELECT i, repeat('x', 190) AS pad FROM range(500) t(i)", "limit": 500},
}


def test_large_gene_list_first_turn_survives_bulky_tool_results(hosted):
    """A broad query in the first turn is trimmed to fit, and the model is then asked to answer."""

    def decide(body):
        if body.get("tool_choice") == {"type": "none"}:
            return [{"type": "text", "text": "Themes: mitosis, DNA replication."}]
        return [BROAD_QUERY]

    runner, bodies, reply = bulky_turn(hosted, decide)
    assert reply == {"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}}
    assert len(bodies) == 2 and "tool_choice" not in bodies[0]
    # Tools off, a reminder after the results, and low effort so thinking leaves room for the answer.
    assert bodies[1]["tool_choice"] == {"type": "none"} and bodies[1]["output_config"] == {"effort": "low"}
    assert bodies[1]["messages"][-1]["content"][-1]["text"].startswith("Tools are unavailable")
    result = json.loads(runner.messages[2]["content"][0]["content"])
    assert result["truncated"] and 0 < result["returned_rows"] < 500
    assert "remaining conversation context" in result["context_note"]


def test_underestimated_tool_output_is_withdrawn_not_fatal(hosted):
    """If the exact count still exceeds the budget, the round's output is withdrawn and the model answers."""

    def count(body):
        last = body["messages"][-1]["content"]
        real = (
            isinstance(last, list)
            and last[0].get("type") == "tool_result"
            and "Result too large" not in last[0]["content"]
        )
        return 40_000 if real else 5_000

    def decide(body):
        return [{"type": "text", "text": "Done."}] if body.get("tool_choice") else [BROAD_QUERY]

    runner, bodies, reply = bulky_turn(hosted, decide, count)
    assert reply["result"]["stopReason"] == "end_turn"
    assert bodies[-1]["tool_choice"] == {"type": "none"}
    assert "Result too large" in runner.messages[2]["content"][0]["content"]


def test_withdrawal_after_the_answer_now_reminder_still_answers(hosted):
    """With little room left the reminder follows the tool results; withdrawing them must leave it intact."""

    def count(body):
        last = body["messages"][-1]["content"]
        if not isinstance(last, list) or last[0].get("type") != "tool_result":
            return 28_000  # The first call: so little room is left that the next must answer.
        return 5_000 if "Result too large" in last[0]["content"] else 40_000

    def decide(body):
        return [{"type": "text", "text": "Done."}] if body.get("tool_choice") else [BROAD_QUERY]

    runner, bodies, reply = bulky_turn(hosted, decide, count)
    assert reply == {"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}}
    results, reminder = bodies[-1]["messages"][-1]["content"]
    assert "Result too large" in results["content"] and results["is_error"]
    assert reminder == {"type": "text", "text": reminder["text"]}
    assert reminder["text"].startswith("Tools are unavailable")


def test_overlong_first_prompt_is_not_reported_as_a_full_conversation(hosted):
    config, path, catalog = hosted
    events = []
    small = config.model_copy(update={"max_input_tokens": 1000})

    def provider(request):
        return httpx.Response(200, json={"input_tokens": len(request.content) // 3})

    async def run():
        async def emit(message):
            events.append(message)

        runner = HostedRunner(
            small,
            catalog,
            path,
            1,
            emit,
            client=httpx.AsyncClient(
                base_url="https://api.anthropic.com", transport=httpx.MockTransport(provider)
            ),
        )
        await runner.prompt(1, first_turn(CELL_CYCLE))
        await runner.close()

    asyncio.run(run())
    assert events[-1]["error"]["message"] == "This prompt is too long for the chat. Please shorten it."


def test_structured_tools(hosted, tmp_path):
    config, path, catalog = hosted

    async def run():
        async def emit(message):
            pass

        runner = HostedRunner(config, catalog, path, 1, emit, state_dir=tmp_path / "state")
        page = await runner.run_tool("amigo_get", {"url_or_id": "/genes/HGNC:1"})
        assert page["url"] == "/genes/HGNC:1" and page["record"]["symbol"] == "GENE1"
        reviews = await runner.run_tool("gene_reviews", {"genes": ["GENE1"]})
        assert reviews["reviews"][0]["action_counts"]["ACCEPT"] == 1
        link = "/enrichment?genes=GENE1&species=human&aspect=F&min=1"
        digest = await runner.run_tool(
            "enrichment_themes", {"query": link, "threshold": 1, "terms": ["GO:0004672"]}
        )
        assert digest["requested_terms"][0]["id"] == "GO:0004672" and digest["themes"]
        # The query is now stored: its ID alone is enough.
        again = await runner.run_tool("enrichment_themes", {"query": digest["query"]["id"]})
        assert again["query"] == digest["query"]
        for name, args in [
            ("amigo_get", {"url_or_id": "genes/HGNC:1"}),
            ("enrichment_themes", {"query": link, "terms": "GO:1"}),
            ("gene_reviews", {"genes": "GENE1"}),
            ("landscape_coverage", {"aspect": "X"}),
            ("landscape_coverage", {"terms": "GO:1"}),
        ]:
            with pytest.raises(ValueError):
                await runner.run_tool(name, args)
        await runner.close()

    asyncio.run(run())


def test_annotate_sequences_tool_returns_the_run_twin(hosted, tmp_path, monkeypatch):
    """The chat agent annotates pasted sequences through the Sequences backend and gets its JSON twin."""
    from tests.sequence_fixtures import GENE1, UNKNOWN, FakeEbi, FakeServices

    config, path, catalog = hosted
    runners = []

    def fake_runner(state):
        runners.append(FakeEbi().runner(state / "jobs.sqlite"))
        return runners[-1]

    monkeypatch.setattr("amigo3.api.SequenceServices", FakeServices().services)
    monkeypatch.setattr("amigo3.api.default_runner", fake_runner)

    async def run():
        async def emit(message):
            pass

        runner = HostedRunner(config, catalog, path, 1, emit, state_dir=tmp_path / "state")
        fasta = f">known\n{GENE1}\n>new\n{UNKNOWN}\n"
        first = await runner.run_tool("annotate_sequences", {"fasta": fasta})
        assert first["url"].startswith("/sequences/q/") and not first["complete"]
        assert [s["status"] for s in first["sequences"]] == ["matched", "pending"]
        assert first["sequences"][0]["gene"]["symbol"] == "GENE1"
        # The server's runner advances the jobs; re-reading the URL gives the finished run.
        for _ in range(3):
            runners[-1].step()
        done = await runner.run_tool("amigo_get", {"url_or_id": first["url"]})
        # This build has no PANTHER trees, so the graft point cannot resolve: subfamily-level placement.
        new = done["sequences"][1]
        assert done["complete"] and new["status"] == "predicted" and new["basis"] == "subfamily"
        assert (
            new["family"]["subfamily_id"] == "PTHR00001:SF1" and new["family"]["graft_point"] == "PTN800001"
        )
        again = await runner.run_tool("annotate_sequences", {"fasta": fasta, "wait_seconds": 5})
        assert again["url"] == first["url"] and again["sequences"][1]["status"] == "predicted"
        for args in [{"fasta": 5}, {"fasta": fasta, "blast": "yes"}, {"fasta": fasta, "extra": 1}]:
            with pytest.raises(ValueError):
                await runner.run_tool("annotate_sequences", args)
        with pytest.raises(ValueError, match="not amino acids"):
            await runner.run_tool("annotate_sequences", {"fasta": ">x\nMK@"})
        await runner.close()

    asyncio.run(run())


def converse(hosted, reply, prompts, tokens=500, **settings):
    """Send prompts in turn; ``reply(body)`` returns response content, or a whole httpx.Response."""
    config, path, catalog = hosted
    events, bodies = [], []

    def provider(request):
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, json={"input_tokens": tokens})
        bodies.append(json.loads(request.content))
        value = reply(bodies[-1])
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(
            200, json={"content": value, "usage": {"input_tokens": tokens, "output_tokens": 50}}
        )

    async def run():
        async def emit(message):
            events.append(message)

        client = httpx.AsyncClient(
            base_url="https://api.anthropic.com", transport=httpx.MockTransport(provider)
        )
        runner = HostedRunner(config.model_copy(update=settings), catalog, path, 1, emit, client=client)
        for identifier, text in enumerate(prompts, start=1):
            await runner.prompt(identifier, [{"type": "text", "text": text}])
        await runner.close()
        return runner

    runner = asyncio.run(run())
    return runner, bodies, events


def spent(runner):
    return float(runner.ledger.usage(1)["used_or_reserved_usd"])


def provider_error(status, kind, **extra):
    return httpx.Response(status, json={"type": "error", "error": {"type": kind, "message": "x"}, **extra})


def test_calls_the_provider_turned_away_do_not_use_up_the_allowance(hosted):
    errors = [
        (400, "invalid_request_error"),
        (429, "rate_limit_error"),
        (500, "api_error"),
        (529, "overloaded_error"),
    ]
    # Each reserves about 10 cents, so 60 of them once used up the $5 allowance.
    prompts = [str(n) for n in range(60)]

    def reply(body):
        return provider_error(*errors[int(body["messages"][-1]["content"][0]["text"]) % 4])

    runner, bodies, events = converse(hosted, reply, prompts, tokens=12_000)
    assert len(bodies) == 60 and spent(runner) == 0
    assert {e["error"]["message"] for e in events} == {
        "The model service is unavailable. Please try again later."
    }


@pytest.mark.parametrize(
    "response",
    [
        provider_error(504, "timeout_error"),
        provider_error(500, "timeout_error"),
        provider_error(500, "api_error", usage={"input_tokens": 5, "output_tokens": 1}),
        httpx.Response(502, text="<html>Bad gateway</html>"),
        httpx.Response(503, json={"message": "upstream connect error"}),
        httpx.Response(500, json=["error"]),
        httpx.Response(200, json={"content": []}),
        httpx.Response(200, text="{"),
    ],
    ids=["504", "timeout as 500", "with usage", "gateway", "proxy", "list", "no usage", "cut off"],
)
def test_calls_that_may_have_been_billed_keep_their_reservation(hosted, response):
    runner, bodies, events = converse(hosted, lambda body: response, ["Hi"])
    assert len(bodies) == 1 and spent(runner) > 0.04 and events[-1]["error"]


THINKING = {"type": "thinking", "thinking": "", "signature": "s"}


@pytest.mark.parametrize(
    "content, stop_reason, message",
    [
        ([], "end_turn", "The model returned an empty reply. Please try again."),
        ([{"type": "text", "text": " \n"}], "end_turn", "empty reply"),
        ([THINKING], "max_tokens", "ran out of room before answering"),
        ([], "refusal", "declined this request"),
    ],
)
def test_empty_reply_is_an_error_and_not_replayed(hosted, content, stop_reason, message):
    def reply(body):
        if body["messages"][-1]["content"][0]["text"] != "one":
            return [{"type": "text", "text": "Hello"}]
        usage = {"input_tokens": 500, "output_tokens": 50}
        return httpx.Response(200, json={"content": content, "stop_reason": stop_reason, "usage": usage})

    runner, bodies, events = converse(hosted, reply, ["one", "two"])
    replies = [e for e in events if "id" in e]
    assert message in replies[0]["error"]["message"]
    assert replies[1]["result"] == {"stopReason": "end_turn"}
    assert bodies[1]["messages"] == [{"role": "user", "content": [{"type": "text", "text": "two"}]}]
    assert spent(runner) == pytest.approx(2 * (500 * 2 + 50 * 10) / 1e6)  # Both calls were billed.


@pytest.mark.parametrize("max_calls", [1, 2, 3])
def test_answer_now_keeps_earlier_thinking_blocks_valid(hosted, max_calls):
    """The provider rejects a thinking block if the system prompt, tools or earlier messages changed.

    https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/prefix-checks
    """

    def signature(body, count):
        prefix = [body["system"], body["tools"], body["messages"][:count]]
        return hashlib.sha256(json.dumps(prefix, sort_keys=True).encode()).hexdigest()

    def reply(body):
        for index, message in enumerate(body["messages"]):
            for block in message["content"]:
                if block["type"] == "thinking" and block["signature"] != signature(body, index):
                    return provider_error(400, "invalid_request_error")
        thinking = {
            "type": "thinking",
            "thinking": "",
            "signature": signature(body, len(body["messages"])),
        }
        if body.get("tool_choice") == {"type": "none"}:
            return [thinking, {"type": "text", "text": "Answer"}]
        call = {"type": "tool_use", "id": "t", "name": "query_sql", "input": {"sql": "SELECT 1"}}
        return [thinking, call]

    runner, bodies, events = converse(hosted, reply, ["one", "two"], max_calls_per_turn=max_calls)
    assert [e["result"]["stopReason"] for e in events if "id" in e] == ["end_turn", "end_turn"]
    assert len(bodies) == 2 * max_calls and len({body["system"] for body in bodies}) == 1
    for body in bodies:
        reminded = body["messages"][-1]["content"][-1].get("text", "").startswith("Tools are unavailable")
        assert reminded == ("tool_choice" in body)


def test_answer_now_reminder_stays_out_of_the_page_transcript(hosted):
    config, path, catalog = hosted
    blocks = [{"type": "text", "text": "Hi"}]

    def provider(request):
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, json={"input_tokens": 100})
        assert len(json.loads(request.content)["messages"][0]["content"]) == 2
        usage = {"input_tokens": 100, "output_tokens": 10}
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Hello"}], "usage": usage})

    async def run():
        async def emit(message):
            pass

        client = httpx.AsyncClient(
            base_url="https://api.anthropic.com", transport=httpx.MockTransport(provider)
        )
        one_call = config.model_copy(update={"max_calls_per_turn": 1})
        runner = HostedRunner(one_call, catalog, path, 1, emit, client=client)
        await runner.prompt(1, blocks)
        await runner.close()

    asyncio.run(run())
    assert blocks == [{"type": "text", "text": "Hi"}]


def test_non_finite_tool_output_is_valid_json_for_the_page(hosted, monkeypatch):
    async def run_tool(self, name, arguments):
        return {"fold": float("inf"), "rows": [[float("nan")]]}

    monkeypatch.setattr(HostedRunner, "run_tool", run_tool)

    def reply(body):
        if len(body["messages"]) == 1:
            return [{"type": "tool_use", "id": "t", "name": "module_flux", "input": {"module": "x"}}]
        return [{"type": "text", "text": "Done"}]

    _, _, events = converse(hosted, reply, ["Hi"])
    json.dumps(events, allow_nan=False)
    outputs = [e["params"]["update"].get("rawOutput") for e in events if "params" in e]
    assert {"fold": "Infinity", "rows": [["NaN"]]} in outputs


def test_a_view_chosen_in_one_tool_call_does_not_reach_the_next(hosted, tmp_path):
    from amigo3.agent_tools import agent_tools

    config, path, catalog = hosted

    async def run():
        async def emit(message):
            pass

        runner = HostedRunner(config, catalog, path, 1, emit, state_dir=tmp_path / "state")
        before = await runner.run_tool("amigo_get", {"url_or_id": "/genes/HGNC:1"})
        assert before["reviews"]
        with pytest.raises(ValueError):  # A page without a JSON twin, but it does set the view cookie.
            await runner.run_tool("amigo_get", {"url_or_id": "/gene.html?profile=public"})
        assert await runner.run_tool("amigo_get", {"url_or_id": "/genes/HGNC:1"}) == before
        # The view still applies to the call that asked for it, and redirects are still followed.
        public = await runner.run_tool("amigo_get", {"url_or_id": "/genes/HGNC:1?profile=public"})
        assert not public.get("reviews")
        link = "/enrichment?genes=GENE1&species=human&aspect=F&min=1"
        client = agent_tools(catalog.path, tmp_path / "state").client
        response = client.get(link + "&profile=public", headers={"accept": "text/html"})
        assert response.status_code == 200 and response.url.path.startswith("/enrichment/q/")
        assert [r.status_code for r in response.history] == [303]
        assert not client.cookies
        await runner.close()

    asyncio.run(run())


def test_waiting_for_sequences_leaves_the_thread_pool_free(hosted, tmp_path, monkeypatch):
    from amigo3.agent_tools import AgentTools

    config, path, catalog = hosted
    ready = []

    def annotate(self, fasta, blast=False, wait_seconds=0, limit=0):
        time.sleep(min(wait_seconds, 1.5))  # As long as a tool that waits by itself holds its thread.
        return {"url": "/sequences/q/x", "complete": False}

    monkeypatch.setattr(AgentTools, "annotate_sequences", annotate)
    monkeypatch.setattr(AgentTools, "get", lambda self, url, limit: {"url": url, "complete": bool(ready)})
    monkeypatch.setattr("amigo3.hosted_chat.WAIT_POLL_SECONDS", 0.05)

    async def run():
        async def emit(message):
            pass

        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        runner = HostedRunner(config, catalog, path, 1, emit, state_dir=tmp_path / "state")
        arguments = {"fasta": ">a\nMKV", "wait_seconds": 120}
        waits = [asyncio.create_task(runner.run_tool("annotate_sequences", arguments)) for _ in range(6)]
        await asyncio.sleep(0.1)
        async with asyncio.timeout(1):
            await asyncio.to_thread(lambda: None)
        assert not any(wait.done() for wait in waits)
        stopped = waits.pop()
        stopped.cancel()
        async with asyncio.timeout(1):
            await asyncio.wait([stopped])
            ready.append(True)
            assert all(result["complete"] for result in await asyncio.gather(*waits))
            # Without a wait, or once the longest wait has passed, the unfinished run is returned.
            ready.clear()
            assert not (await runner.run_tool("annotate_sequences", {"fasta": ">a\nMKV"}))["complete"]
            monkeypatch.setattr("amigo3.hosted_chat.MAX_WAIT_SECONDS", 0.1)
            assert not (await runner.run_tool("annotate_sequences", arguments))["complete"]
        await runner.close()

    asyncio.run(run())
