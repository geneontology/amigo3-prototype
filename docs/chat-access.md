# Chat membership and usage tiers

Public browsing and GitHub sign-in are separate from permission to use chat.
`AMIGO3_CHAT_POLICY_FILE` selects a private JSON policy with numeric GitHub IDs
and daily allowances. With a chat policy on a public site, any GitHub user can
sign in. Only identities with a positive allowance may access chat HTTP routes
or WebSockets. Private-site login restrictions continue to apply independently.

Hosted research chat uses the Claude Messages API and a fixed set of read-only
tools: schema inspection, read-only SQL, build provenance, AmiGO link instructions,
module flux, and the structured `enrichment_themes`, `gene_reviews`,
`annotate_sequences` and `amigo_get` tools described in [chat](chat.md).
`annotate_sequences` can queue InterProScan and BLAST jobs at EMBL-EBI under the
site's contact address and limits ([sequence annotation](sequence-annotation.md)). It never
starts a general-purpose agent, shell, terminal or user-selected executable. SQL
external access is disabled and each query has memory, time and result limits.
The existing local ACP command remains loopback-only; these allowances do not
meter local ACP agents.

Hosted HTTP mutations require a matching Origin; WebSockets require both the
configured HTTPS Origin and Host plus an eligible GitHub login. Sessions are
isolated by login, with a per-account concurrency limit and a global session cap.
Users can see daily spending/reservations in the chat page. Messages and selected
query results are sent to Anthropic; no AWS or GitHub credentials enter model
requests. The hosted service exposes no workspace-file creation tools.

## Generate membership from GOC metadata

The initial membership rule is every individual GitHub account explicitly listed
under `accounts.github` in `geneontology/go-site/metadata/users.yaml`. Inclusion
means eligibility for this pilot, not proof of current employment or Noctua edit
rights. Historical records without a GitHub account grant no access. Missing
accounts and non-user accounts are reported and excluded; other API failures
abort the update. Existing handle-to-ID changes require operator review.

The importer resolves a pinned source commit and records numeric IDs, so changing
a handle cannot silently transfer an existing grant. Use the authenticated GitHub
CLI to stay within API limits. Keep the output outside the repository:

```bash
uv run python deploy/goc_users.py \
  --policy ~/.local/share/amigo3-deploy/preview/chat-policy.json \
  --member-daily-cents 500 --site-daily-cents 5000
# Inspect additions, removals and unresolved accounts; repeat with --write to save.
```

These example limits are $5/member/day and $50/day overall. For an existing
policy, the importer preserves budgets and updates only membership and
source provenance. Repeat the same command to preview later membership changes.
Updates are deliberate, not fetched during user requests. Upload the reviewed
policy separately from data releases and atomically replace its runtime file.
Mount the containing directory so replacements are visible inside containers.

An example policy is:

```json
{
  "member_ids": [1234, 5678],
  "member_daily_cents": 500,
  "public_daily_cents": 0,
  "site_daily_cents": 5000,
  "source": {}
}
```

An absent, invalid or zero-allowance policy denies chat. Initial invalid policy
configuration prevents startup. Membership removal blocks new chat requests and
terminates existing agent work within the policy polling interval (five seconds),
while leaving the user's public-site login intact.

For a future general-user trial, set a small positive `public_daily_cents`.
Anonymous users still cannot use chat. Both tiers must share the same site-wide
spending cap, and counters must use numeric GitHub IDs rather than login sessions.

## Additional power users outside the GOC roster

Grant selected GitHub users the same member allowance without changing
`users.yaml`. Keep these deployment-specific grants in the private policy:

```bash
uv run python deploy/goc_users.py \
  --policy ~/.local/share/amigo3-deploy/preview/chat-policy.json \
  --add-user USERNAME --add-user ANOTHER_USERNAME
# Inspect the resolved IDs, then repeat with --write.
just aws chat-configure
```

The policy records these grants separately under
`source.additional_github_accounts` and combines their numeric IDs with the GOC
IDs in `member_ids`. The deployed app already understands this policy format:
no image build, data rebuild, or restart is needed. The member daily allowance
and site-wide cap apply to both groups; spending history is preserved.

Later GOC imports preserve the additional grants. Adding or removing users uses
the existing pinned roster without fetching it again; add `--refresh-goc` to
refresh both in one operation. With neither user-editing flag, the importer
refreshes the GOC roster as before. Unknown accounts, organizations, API errors,
and changed handle-to-ID mappings abort an addition without writing the policy.
Additional grants stay pinned to their recorded numeric IDs across renames;
review them explicitly when access should end.

Remove a grant using its recorded username:

```bash
uv run python deploy/goc_users.py \
  --policy ~/.local/share/amigo3-deploy/preview/chat-policy.json \
  --remove-user USERNAME
# Inspect the change, then repeat with --write and run just aws chat-configure.
```

Removing an additional grant leaves any GOC-derived grant in place. Otherwise,
the user falls back to `public_daily_cents` (zero by default). Roster changes and
additional grants remain distinct, and removal never edits `users.yaml`.

### Import a complete YAML list

Give each supplemental list a name. Its location can be a local file, an HTTPS
URL returning YAML, or a GitHub repository/file reference:

```bash
uv run python deploy/goc_users.py \
  --policy ~/.local/share/amigo3-deploy/preview/chat-policy.json \
  --users-source collaborators=/absolute/path/power-users.yaml

# Alternatives for the same named source:
# --users-source 'collaborators=https://example.org/power-users.yaml'
# --users-source 'collaborators=github://OWNER/REPO/config/power-users.yaml?ref=main'
```

As with individual grants, inspect the preview, repeat with `--write`, then run
`just aws chat-configure`. Repeat `--users-source NAME=LOCATION` to import multiple
lists together. The YAML may be a list of usernames:

```yaml
- alice
- bob
```

It also accepts `users: [alice, bob]` or the GOC record format:

```yaml
- name: Example collaborator
  accounts:
    github: alice
```

Only explicit GitHub accounts grant access; other GOC record metadata is ignored.
GitHub sources use authenticated `gh api`, including for private repositories.
The importer resolves the selected ref to a commit before reading the file;
omitting `ref` selects the repository's default branch. A bare
`github://OWNER/REPO` selects its root `users.yaml`. HTTPS URLs must serve the
YAML bytes, not a GitHub HTML file-view page. Every source records a SHA-256
checksum; GitHub sources also record the exact commit. Source locations and
resolved account IDs are stored in the private policy's `source.additional_sources`.

Refresh saved supplemental lists explicitly:

```bash
uv run python deploy/goc_users.py \
  --policy ~/.local/share/amigo3-deploy/preview/chat-policy.json \
  --refresh-users
# Add --refresh-goc to refresh the GOC roster in the same operation.
# Inspect the preview, repeat with --write, then run just aws chat-configure.
```

A refresh replaces membership from each selected source: removing someone from
that file removes that source's grant. Individual `--add-user` grants, the GOC
roster, and other sources remain independent; access continues if any still
grant it. Normal GOC refreshes preserve saved supplemental lists without fetching
them. To remove a whole list, use `--remove-source collaborators` instead of
importing an empty file. Empty/malformed lists, missing or non-user GitHub accounts,
HTTP/API errors, and identity changes abort the entire update before writing.
Downloads are limited to 2 MiB. Remote sources are never fetched during sign-in
or chat requests, and policy changes require no rebuild or restart.

## Configure and deploy

Personal files live in `~/.local/share/amigo3-deploy/preview/`, outside Git:

- `chat-policy.json`: membership and daily budgets; edit this to change quotas.
- `hosted-chat.json`: reviewed model, context/output/turn limits and ledger path.
- `settings.json`: AWS profile and secret reference; no model key value.

Create `hosted-chat.json` with:

```json
{"model": "claude-sonnet-5-5", "ledger": "/var/lib/amigo3/chat/spend.sqlite"}
```

Import an existing `GO_ANTHROPIC_API_KEY` environment variable, or use the hidden
prompt if it is absent. There is no need to copy it into a local `.env` file:

```bash
just aws chat-secret
just aws chat-configure
just aws release
just aws session
# Activate using the amigo3-deploy command printed by release.
```

`chat-secret` merges the model key into the deployment's existing Secrets Manager
credential document. OAuth-secret rotation preserves the model key. The EC2
installer writes credentials into its root-readable env file, which Compose
passes to the app. Terraform state, user data, release archives and images never
contain the key.

`chat-configure` stages reviewed policy and runtime files and the updated installer
through SSM. It does not replace EC2 or restart the running release. Initial setup
creates the ledger once and records initialization in private settings. A later
replacement host must restore the ledger; the helper refuses to recreate it.
After initial activation, rerunning `chat-configure` updates membership and quotas
without a restart; model/runtime changes require restarting the app. Data/code
releases preserve the hosted-chat configuration and ledger.

## Context budget

`max_input_tokens` bounds every model call in a turn, not just the first. Each
tool result is sized against what is left of that budget before it is added:
query rows are cut to the longest prefix that fits (flagged `truncated`, with a
`context_note`), and other oversized output is replaced by a request to aggregate
or narrow the query. When little room remains, or on the turn's last permitted
call, the model is called with tool use disabled, a reminder after the tool results
and low effort, so it answers from what it has: Sonnet 5.5 thinks by default and
thinking counts against `max_output_tokens`, so without this the forced call can
spend its output on thinking and return no text.
If the exact token count still exceeds the budget, that round's tool output is
withdrawn and the model is asked to answer. A first prompt that alone exceeds the
budget is reported as too long; "This conversation is full" means earlier turns
fill the budget and a new session is needed.

## Spending accounting

`BudgetLedger` stores reservations in SQLite, using an immediate transaction to
enforce per-user and whole-site daily limits across concurrent processes. Amounts
are integer microdollars and days are UTC. The adapter must reserve a conservative
maximum before **each** billable provider call, then settle once using confirmed
usage. A reservation is released only when the provider itself answers with an error
and no usage, such as "overloaded". Unknown outcomes (a timeout, a dropped connection,
a gateway's error page), cancellation and crashed requests retain their reserved
amount. Reopening a browser, signing in again or restarting the app does not reset
the ledger. Token-count estimates receive a conservative reservation margin;
settlement uses reported usage and reviewed model prices. Unknown responses retain
the full reservation. Rates must be reviewed before adding or changing models.
These are application usage limits, not a provider-account hard spending cap;
other consumers of the same API key are not counted. Configure a provider-side
budget separately if an account-wide ceiling is needed.

Keep the ledger outside release directories on persistent storage. A replacement
host must restore it before chat is enabled; an empty replacement ledger would
reset that day's counters. The ledger is on the instance's EBS volume, outside
release directories, and survives application updates/restarts. Before replacing
EC2, take a consistent SQLite backup and restore it to the new host as UID 10001,
mode 0600. Do not destroy the old host before securing this state.

Validation:

```bash
uv run --extra chat pytest tests/test_chat_access.py tests/test_auth.py tests/test_private_site.py
```
