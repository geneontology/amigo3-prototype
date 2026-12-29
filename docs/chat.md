# Agentic research chat

For the EC2 pilot, see [hosted research chat and access tiers](chat-access.md).
That mode uses Claude's API with fixed read-only tools and per-account budgets.
The local ACP agent integration documented below remains available separately.

The `/chat` page connects to an ACP agent through the local FastAPI server. It
supports multi-turn sessions, streamed responses, Markdown and record links,
plans, tool input/output, explicit permission choices, cancellation, a session
list with switching and deletion, session/global approval policies, a workspace
file browser, and downloadable JSON transcripts. The existing browser links to it from its
main navigation. Chat is optional; search does not need an agent or Node.js.
[Optional GitHub login](login.md) gates chat while keeping public browsing available.

## Run with Claude

After building an AmiGO dataset as described in the README:

```bash
uv sync --extra chat
# Requires Node.js 22+; the adapter uses the Claude Agent SDK.
npm install -g @agentclientprotocol/claude-agent-acp
# Authenticate Claude using your existing Claude setup, or supply the provider's
# supported credentials in the server environment.
uv run --extra chat amigo3 serve --backend duckdb --chat-command 'claude-agent-acp'
```

Open http://127.0.0.1:8030/chat. The same option works with the Solr backend:
chat always queries the integration DuckDB for the **server's pinned build**,
including when `published.json` points to a different build from `current.json`.
The adapter runs on the server machine, with that user's provider credentials.
Provider charges and authentication belong to the chosen agent.

`--chat-command` accepts an executable and arguments, parsed without a shell.
For another ACP v1 stdio agent, replace the command. Use absolute paths for
file arguments, because agents start in a temporary working directory. The
browser cannot choose executables, working directories, or MCP servers.
Authentication methods advertised by an agent are shown if session creation
fails; terminal-based authentication may need to be completed outside the page.

## Protocol and tools

```text
Chat page ← ACP JSON-RPC / WebSocket → FastAPI bridge
                                         ↕ newline-delimited ACP / stdio
                                      ACP agent
                                         ↕ MCP / stdio
                                 AmiGO DuckDB tool server
                                         ↓
                                 pinned integration.duckdb
```

Each browser tab keeps a reconnect key in sessionStorage. Its server session owns
one adapter process and one event history, independently of the WebSocket. `initialize`,
`authenticate`, `session/new`, `session/prompt`, `session/cancel`, agent updates,
and permission request/reply messages cross the bridge. The bridge supplies the
session working directory and the `amigo3-duckdb` MCP server. The UI does not
advertise client filesystem or terminal capabilities. Permission requests are
shown as explicit choices from the agent. By default, every request waits for a
decision; users can enable automatic approval for a session or globally.
Only one prompt can be in flight. Navigation and reload detach the WebSocket;
the agent can keep working, and pending permissions follow the selected policy.
Reconnecting restores messages, plans, tool activity, pending permission choices,
and the current turn state, then reattaches to the same process. New session keeps
the previous conversation available in the Sessions sidebar. Explicit deletion,
server shutdown, or 30 minutes continuously disconnected terminates the adapter
process group and removes its temporary directory.

When the connection drops, the page tries again after 1.5 seconds, then at doubling
intervals up to 30 seconds. The conversation stays on screen, and its transcript can
be downloaded, until the server restores it. If the server no longer has the session
(it restarted, or 30 minutes passed), the page keeps the conversation for download
instead of replacing it with an empty one. The bridge refuses another website's
handshake outright. It accepts its own pages and then closes with a code and reason,
because browsers hide both when a handshake is refused:

| Code | Meaning | The page |
| --- | --- | --- |
| 4401 | Not signed in, or the login ended | Asks to sign in |
| 4403 | Account not approved for chat | Shows the reason and stops |
| 4409 | Session open in another page | Shows the reason; attaches once that page lets go |
| 1008 | Chat not enabled, or an invalid connection | Shows the reason and stops |
| 1011, 1013 | Agent failed to start; no free session | Shows the reason and tries again |

The MCP server can also be used directly by other agents:

```bash
uv run --extra chat python -m amigo3.chat_tools --build /absolute/path/to/data/builds/BUILD_ID
```

It provides:

- `database_schema(table?)`: table and column discovery, optionally for one table.
- `query_sql(sql, limit=100)`: one SELECT or WITH query, up to 500 rows and 100KB
  of row data, with column types, SQL, build ID, and explicit truncation. Infinite
  and undefined numbers, as from `3/0`, are returned as the text `Infinity` or `NaN`.
- `build_manifest()`: counts, source versions, and checksum provenance.
- `ui_skill(name="ui-links")`: the packaged UI integration skill for constructing
  enrichment, record and search links, with parameter definitions and examples.
- `enrichment_themes(query, threshold=0.05)`: for an enrichment query ID or link,
  passing terms grouped into themes of redundant terms (each term joins the theme
  whose leading term's study genes it overlaps most, Jaccard ≥ 0.3), driver genes
  per theme, study genes no passing term explains, and flags for very general
  terms (≥ 500 genes or 2% of the background) and terms resting on 1–2 genes,
  plus the unexplained genes' own annotations (most specific first). `terms`
  (optional GO IDs, such as curated expected terms) adds each one's rank, p/FDR,
  theme and genes. All tested terms are read, not only the 2,000 the result lists.
  MGSA terms pass and rank by their posterior (≥ 1 − threshold), which is included;
  a term merged into another names it under `same_genes_as`. Genes are named by
  symbol, with the ID added where study genes share one.
- `gene_reviews(genes, species?)`: AI gene review summaries for up to 25 genes:
  description, core functions with their GO terms, annotation action counts, each
  changed annotation with its action and reason, and proposed new terms.
- `annotate_sequences(fasta, blast=false, wait_seconds=0)`: annotates protein
  sequences through the [Sequences](sequence-annotation.md) backend and returns that
  run's JSON twin and short link (`/sequences/q/{id}`). Proteins in UniProtKB are
  matched exactly; new ones are searched with InterProScan (and BLAST with `blast`),
  which takes minutes: the run says `complete: false` and lists pending sequences
  until the server's job runner finishes them. `wait_seconds` (up to 120) waits; else
  re-read the link with `amigo_get`. Terms carry evidence and confidence.
- `landscape_coverage(aspect="all", species?, term?, terms?)`: coverage of the
  [GO landscape](landscape.md): totals and the map clusters with the most
  experimentally annotated genes on terms no GO-CAM uses; with `term`, its cluster,
  counts and nearest terms on the map; with `terms`, the coverage of that set.
- `amigo_get(url_or_id)`: the JSON twin of any AmiGO page (see below) or a stored
  query ID. Large results keep their shape, with cut lists named under `trimmed`.

The structured tools answer the standard enrichment and review questions in one
call each, so an agent need not reconstruct them from SQL over review documents.
They are served by an in-process copy of the app on the same build and query
store (`--state`), with every feature visible.

SQL runs against a read-only attachment using a private DuckDB connection.
External access is disabled, configuration is locked, queries are interrupted
after 15 seconds, and memory/threads are limited. Writes, multi-statement SQL,
file/URL reads, and extension loading are rejected. These restrictions apply to
**the database tools**, not to all capabilities of the selected ACP agent.

For Claude Code ACP agents (`claude-agent-acp`), the bridge also sends session
options (`_meta.claudeCode.options`, replacing any the browser sends): the AmiGO
tools are pre-approved and loaded up front (`ENABLE_TOOL_SEARCH=false`), so
normal research needs no ToolSearch step and no approval. Of Claude Code's own
tools only Write is offered, still behind approval, to save a file the user asks
for in the session workspace; shell, file-reading, web and subagent tools are not
offered. Other ACP agents ignore these options and keep their own tools, governed
by their permission requests.

## Short query links and JSON twins

Running an enrichment stores its parameters and gives the page a short link,
`/enrichment/q/{query_id}`. The ID is the first 100 bits (20 base32 characters) of
a SHA-256 over the normalized parameters: validated, defaults and display settings
removed, gene lists deduplicated (case-insensitively) and sorted. The same
analysis therefore keeps the same ID across releases; the build that computed a
result is reported beside it (`build_id`, and `created_build` for the first run).
Display settings (`fdr`, `show_all`, graph view, `view`) stay as URL parameters.
A long `/enrichment?genes=...` link that runs redirects to its short form; prefill
links (`run=0`) are unchanged. `POST /api/queries {kind, params}` stores a query,
`GET /api/queries/{id}` returns it, `/result` computes it and `/themes` digests it.

Queries live in SQLite under `AMIGO3_STATE_DIR` (default `data/state`), outside
the release data. New IDs are limited to 120 per client address per 10 minutes
(repeats are free), parameters to 64 KB, and the store to 200,000 entries, beyond
which the longest-unused tenth is forgotten. The server keeps recently read enrichment
results in memory (up to 64 MB compressed, by query and build), so reading `/result`
and `/themes` again does not repeat the analysis.

Every page also answers as JSON at its own URL: send `Accept: application/json`
(without `text/html`) or add `?format=json`. Pages advertise it with
`<link rel="alternate" type="application/json">`. The twin is the API route the
page itself calls (for example `/genes/{id}` → `/api/genes/{id}`, `/` →
`/api/search`), so it has the same data, access checks and view profile.

## Moving between chat and components

The agent is instructed to read the `ui-links` skill before offering links to UI
operations. The skill lives in `src/amigo3/skills/ui-links.md` and is served through
MCP, so it works with ACP agents without relying on adapter-specific skill discovery.
It describes how to carry real query results into enrichment, including organism,
background, evidence and method choices, URL encoding, and handling incomplete or
oversized gene lists. Links use the server's pinned build, not historical snapshots.

For example, `/enrichment?genes=GENE1%2CGENE2&species=human&aspect=F&run=0`
prefills the form for review. The user clicks **Run enrichment** to execute it.
Existing links without `run=0` retain their automatic execution behavior, unless their
species cannot be analysed in this build: the page then fills in the form and says why.

**Chat about this** actions start a conversation from the component in front of you.
They appear when chat is enabled and the user can access it. With GitHub login
configured, they require sign-in; local installations without login keep their
existing chat access. Each action opens a fresh session with an editable draft,
leaving previous conversations and drafts intact. No prompt is sent until **Send**.

| Where | Action | Draft asks the agent to | Context in the draft |
| --- | --- | --- | --- |
| Annotation search results, evidence dialogs, gene-page annotations | Chat about this | Evaluate the annotation against its cited papers and any AI gene review assessment | Annotation record, matched review assessments, cited papers (metadata and cached abstract) |
| Enrichment results | Chat about these results | Group terms into themes, name driver and unexplained genes, flag weak terms, and check gene annotations and reviews for missed functions, keeping the statistics as the anchor | Query ID and short link, parameters, counts, up to 25 passing terms with IDs, statistics and up to 25 genes each, each study gene once (symbol to ID), inputs not analysed |
| Reference pages | Chat about this paper | Summarise the paper and check the annotations and reviews that rely on it | Bibliographic record, cached abstract, review assessments and quotations, annotated genes and terms |
| Gene-page review references | Chat about this paper | The same, for how this gene's review uses the paper | As above, limited to this gene's review |
| Gene-page review summary | Chat about this review | Assess core functions and annotation decisions, find missed evidence, list suggested changes | Review paths, description, core functions, assessment action counts |
| Unmatched and proposed review assessments | Chat about this assessment | Check one review decision and say what the review should say instead | Assessment entry, cited paper and its assessment in the review |
| Research reports | Chat about this report | Separate supported conclusions, new hypotheses and contradictions | Report metadata, contents, original question, report text excerpt |

Assessments matched to an upstream row travel with that annotation's action rather
than adding a second button. The enrichment draft follows the conclusion of
[TALISMAN](https://arxiv.org/abs/2305.13338): language-model gene set summaries
can be plausible, but they do not give reliable scores and are no replacement for
statistical enrichment. The draft therefore anchors interpretation on the computed
table and the build's annotations and reviews. Papers are discussed from the
cached abstract only; AmiGO does not publish full text, and the draft asks the
agent to say when a judgement needs it.

The handoff URL is `/chat?about={kind}&id={id}&build={build_id}&from={page_path}&breadcrumbs={json}`,
with percent-encoded values. `kind` is `annotation`, `reference` (optionally with
`gene`), `review` (optionally with a review `entry` ID), `report` or `enrichment`.
The older `/chat?annotation={id}` form still works. Chat fetches the canonical
record for the kind from the API rather than trusting page state, and includes
it with the build ID, source page URL (including filters/hash) and breadcrumbs.
A source URL longer than 300 characters, such as an enrichment link carrying a
pasted gene list, is reduced to its page path: the context already holds its values.
Enrichment results have no record URL: the page stores a summary of the completed
run, with the threshold its table shows, in the tab's sessionStorage under a
one-time `handoff` key, which chat reads and removes. Form edits made after the
run do not change the handoff; its source page is the run's own link. A
stale build, unavailable record or missing handoff produces an error; external
source-page URLs are rejected. Navigation context is treated as data. Hosted chat
limits a turn to 20,000 characters, and the first turn also carries the agent
instructions, so the composer and handoff drafts reserve their length. Context
that does not fit is trimmed, largest lists and texts first, and the cuts are
listed under `trimmed_for_chat_draft`.
After the draft is saved, the handoff parameters are removed from the current URL,
so reload restores the same session and draft. At the session limit, delete a
conversation and reload the handoff URL to try again.

## Approvals and workspace files

The Sessions sidebar highlights conversations waiting for approval, including the
number of pending requests and the first tool's title. Waiting sessions sort to
the top. The conversation status also says **Waiting for approval**. Background
session status refreshes every five seconds.

**All sessions** sets the default to **Ask for approval** or **Allow all**.
**This session** can inherit that setting, always ask, or allow all. A session
override takes priority over the global setting. The permission card also has an
**Allow all in this session** shortcut. Changing to Allow all immediately resolves
pending requests as well as future ones, including when a session is detached.
These policies run on the server and survive navigation, but reset when the
server restarts. Global defaults apply to new sessions too. With GitHub login,
“All sessions” applies only to chats belonging to the current login session.

Automatic approval selects an allow option actually offered by the agent,
preferring `allow_once` so switching back to Ask takes effect on future requests.
If only `allow_always` is offered, the agent may remember that grant; switching
back cannot revoke permissions already remembered by the agent. Requests with no
allow option remain pending. Stop cancels outstanding requests. Each decision is
recorded in the transcript, with automatic approvals labeled by policy scope.
Allow all affects ACP tool approvals, including shell/file/network requests if
the agent offers them; the DuckDB tools' read-only restrictions still apply.

Each session already has its own temporary working directory, passed to the ACP
agent as `cwd`. **Workspace files** shows its actual path and files, including
subfolders. It refreshes after tool activity and completed turns, with a manual
Refresh button. Select a file to preview plain text or download it. Text previews
are capped at 200 KB, downloads at 10 MB, and directory listings at 500 entries.
Binary files can be downloaded; HTML is displayed as text. The viewer is
read-only, rejects traversal, and does not follow symlinks or open special files.
This confines the viewer, not the agent's own filesystem tools.

Workspace files share the session lifetime: download anything to keep before
deleting the session, restarting the server, or leaving it disconnected for
30 minutes. The viewer is not a durable artifact store.

The local HTTP API adds `PUT /api/chat/permissions` (`mode: ask|allow`) and
`PUT /api/chat/sessions/{key}/permissions` (`mode: inherit|ask|allow`), both with
matching-Origin checks. Read-only file routes are
`GET /api/chat/sessions/{key}/files?path=.` and
`GET /api/chat/sessions/{key}/file?path=relative/path&download=false`.

## Existing UI evaluation

Reviewed for this implementation on 2026-10-10:

| Candidate | What can be reused | Fit here |
| --- | --- | --- |
| [acp-components](https://github.com/zvzuola/acp-components) | React workbench/chat, tool calls, permissions, and a framework-independent ACP core | Closest component library; adopting its UI would introduce React and a frontend build into the existing plain-JavaScript app. Worth revisiting for a larger workbench. |
| [ACP UI](https://github.com/formulahendry/acp-ui) | Full desktop/mobile/web client, with remote ACP over WebSocket | Useful standalone client; not a drop-in widget for the existing page. Its browser deployment would need a same-origin transport arrangement here. |
| [assistant-ui ExternalStoreRuntime](https://www.assistant-ui.com/docs/runtimes/custom/external-store) | React chat components with custom runtime state | A possible rendering layer, but ACP lifecycle and permission handling still need an adapter. |
| [claude-agent-acp](https://github.com/agentclientprotocol/claude-agent-acp) | Claude Agent SDK exposed through ACP, including client MCP servers | Selected as the documented agent adapter, rather than building a provider-specific agent loop. |

### Agentic UI patterns

The follow-up review uses the [ACP tool-call and permission contract](https://agentclientprotocol.com/protocol/v1/tool-calls),
[Zed's tool permission controls](https://zed.dev/docs/ai/tool-permissions), and the
[acp-components workbench architecture](https://github.com/zvzuola/acp-components/blob/main/docs/ARCHITECTURE.md)
as references. Their patterns informed the following scope:

| Pattern | AmiGO implementation |
| --- | --- |
| Session attention/status | Waiting badges, pending counts and tool titles, waiting-first ordering |
| Permission policy and decision history | Global default, session overrides, manual choices, visible automatic decisions |
| Agent progress and interruption | Existing streamed answers, plans, tool details and Stop control |
| Workspace inspection | Real session directory, folder navigation, text previews and downloads |
| Conversation continuity | Existing session list, reconnect/replay, independent drafts and transcript export |

The integration keeps the existing frontend stack. `/api/chat/acp` carries
ACP JSON-RPC objects without a bespoke chat-event translation, leaving a path to
replace the thin UI with ACP components later. Third-party clients must respect
the bridge's supported methods. Plain ACP connections without a `connection`
query parameter retain the ephemeral connection lifecycle. The integrated page
uses `amigo/restore`, `amigo/user_prompt`, `amigo/permission_resolved`, and `amigo/close` bridge extensions for
reconnection; native ACP session loading/listing, terminal access, filesystem
capabilities, and agent mode/model controls
are not implemented. This is not a claim of full interoperability with every UI.

Protocol references: [initialization](https://agentclientprotocol.com/protocol/initialization),
[session setup and MCP servers](https://agentclientprotocol.com/protocol/session-setup),
[tool calls and permission outcomes](https://agentclientprotocol.com/protocol/tool-calls).

## Current boundaries

This is a local agent integration. Optional GitHub login separates chat state by
login session; it does not isolate agent processes from the server account. The CLI requires a loopback host when
chat is enabled. The bridge checks loopback peers, local Host headers, and a
matching browser Origin. Do not place it behind a public proxy; authenticated
multi-user hosting and process isolation would require additional design.

Sessions and their event histories are held in server memory, with a 30-minute
grace period after disconnect. Back navigation, reload and temporary connection
loss reattach to the same agent; unsent drafts are kept in the tab as well.
Starting a new session or switching to another detaches the previous conversation
without interrupting its turn. Drafts are saved separately for each session.
The sidebar shows automatic titles from the first user question, activity status,
message counts, and last update times. Sessions open in another tab are marked
and cannot be attached twice. Delete explicitly stops the agent and removes its
transcript. Server restarts and grace period expiry clear the session; there is no disk-backed session history. Up to
eight retained sessions are supported, with a 16MB transcript limit per session.
`GET /api/chat/sessions` lists metadata and `DELETE /api/chat/sessions/{key}` removes
a session. Both are restricted to the local host; deletion also requires a
matching Origin. Without login this is a single-user list. When GitHub login is configured, it
contains only the current login session’s chats (not durable account history).
The transcript download records user messages and
received ACP events (including tool results), so it can contain research data.
Agent-rendered HTML and remote images are disabled in Markdown. This first UI
accepts text prompts; attachments, thought rendering, and interactive terminals
are outside its current scope.

## Verification

```bash
uv run --extra chat pytest
uv run ruff check .
uv run ruff format --check .
uv run --extra chat python scripts/check_chat_browser.py
```

The chat tests cover real MCP stdio calls against a fixture DuckDB, SQL boundaries
and timeout, ACP subprocess streaming and permissions, follow-up turns,
cancellation, reconnection to the same process with pending permissions, grace
period expiry, shutdown cleanup, cross-origin rejection, and Markdown safety. The browser smoke test starts its own fixture server and deterministic
ACP agent; it does not require provider credentials or make model calls. It
checks answer-link navigation followed by Back, reload, unsent draft restoration,
returning to a turn that is waiting for permission, switching between sessions
with independent drafts, and deleting both active and detached sessions. Approval
tests cover pending/background grants, session overrides, policy revocation,
new-session inheritance and decision replay. File tests cover traversal,
symlinks, special files, binary/large files, listing bounds, text preview safety,
folder navigation and downloads. Browser checks exercise both policy scopes and
the session shortcut without making model calls.

The implementation was also checked with `claude-agent-acp` 0.89.1: ACP v1
initialization and session creation with the AmiGO MCP configuration succeeded.
No live model prompt was sent in that check. Process-group cleanup currently
targets macOS/Linux.
