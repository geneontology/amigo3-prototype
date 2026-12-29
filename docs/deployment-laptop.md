# Deploy from a laptop

Load, build and index AmiGO on the laptop. Upload the application image to ECR and
a complete DuckDB/Parquet/Solr release to S3. EC2 only downloads and serves these
artifacts; the laptop can go offline after activation.

`just aws` wraps the [full AWS deployment procedure](deployment.md). It uses
`~/.local/share/amigo3-deploy/preview/` for personal settings, Terraform state,
saved plans, archives and release receipts. Nothing account-specific needs to be
added to the checkout, even in ignored files. Keep this directory private and
backed up: losing Terraform state makes managing existing resources difficult.
Use the same directory across worktrees. This is a single-operator local-state
workflow; coordinate a shared backend before adding other deployment operators.

If you already deployed using `terraform/terraform.tfstate` in a checkout, migrate
that state before using this helper. Do not plan against an empty state for an
existing deployment. The helper does not automatically migrate existing state.

## Once: tools, AWS login and private settings

Install Terraform >= 1.9 and < 2, AWS CLI v2, the AWS Session Manager plugin,
Docker with Buildx, `uv`, and `just`. Start Docker. For local indexing, the native
Solr runner also needs Java 17+. The native runner keeps Solr's backup files
directly accessible to the release packager on macOS.

Choose a separate AWS CLI profile for the intended account. For a new standalone
account, AWS CLI >= 2.32 supports [browser sign-in using your console login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html):

```bash
aws login --profile amigo3-login --region us-east-1
aws configure set region us-east-1 --profile amigo3
aws configure set credential_process \
  'aws configure export-credentials --profile amigo3-login --format process' \
  --profile amigo3
```

Use the new account in the browser. The `amigo3-login` profile holds the browser
session; `amigo3` exposes its temporary credentials to Terraform's pinned provider,
which predates this login method. No access keys need to be created. If the new
CLI was installed alongside an older version, use its absolute executable path
both for `login` and inside `credential_process`. Refresh an expired session by
running the same login command again. Existing profiles can be left unchanged.

If your account instead uses IAM Identity Center, [configure SSO and log in](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html):

```bash
aws configure sso --profile amigo3
aws sso login --profile amigo3
```

Other AWS credential methods work too; the helper always uses the named profile.
Check it before proceeding:

```bash
aws --profile amigo3 sts get-caller-identity
```

From the repository root, initialize settings. Substitute your profile, real
hostname and numeric GitHub ID. Enter your expected AWS account ID at the `read`
prompt so its value does not need to appear in a checked-in command or script:

```bash
# Find your numeric GitHub ID (or use: gh api users/HANDLE --jq .id).
gh api user --jq .id
read -r AMIGO_ACCOUNT
just aws init --profile amigo3 --account "$AMIGO_ACCOUNT" \
  --hostname amigo.example.org --github-id 123456
unset AMIGO_ACCOUNT
just aws doctor
```

For an IP-only preview, replace `--hostname amigo.example.org` with `--ip`.
Terraform allocates a stable Elastic IP and uses it for the HTTPS URL and GitHub
callback. Caddy 2.11.9 requests and renews a public Let's Encrypt IP certificate
using its short-lived profile. No DNS setup or local certificate installation is
needed. Keep ports 80/443 reachable for certificate validation and renewal.

`init` writes only local files. All subsequent commands verify the AWS account
against these private settings before doing any work. Terraform also has an
account restriction. Ambient AWS access keys and Terraform environment overrides
are excluded so they cannot silently change the configured profile or state path.

Edit `~/.local/share/amigo3-deploy/preview/settings.json` to change the profile,
region, hostname, allowlist, instance size or local data/Solr paths. Optional
Terraform settings such as `budget_email` go inside its `terraform` object.
Defaults are a private site, `us-east-1`, `t3.large`, and 100 GiB disk.

For an existing build, pass `--data /absolute/path/to/data` and
`--solr-home /absolute/path/to/server/solr` to `init`. The Solr home contains
`amigo3_BUILD_ID` directories. Paths are saved as absolute paths, so moving to a
different code worktree does not silently select different data. The packager
selects the build and core recorded in `published.json`. The optional top-level
`solr_config` setting overrides the effective Solr `conf` directory.

For another deployment directory, put `--home /absolute/private/path` **before**
the subcommand on every invocation, e.g. `just aws --home /path/to/deploy plan`.

## Once: prepare the host

```bash
just aws plan
# Review the resources, instance size and storage above before creating them.
just aws apply
just aws outputs
```

`plan` snapshots the checkout's infrastructure source into the private directory.
`apply` applies exactly that saved plan and creates billable resources; it does
not refresh the source or ask a second Terraform confirmation. After changing
settings or infrastructure, rerun `plan` and review it before `apply`.

With `--ip`, skip DNS and use the `url` output directly. Otherwise, point your
hostname's DNS A record to the `public_ip` output. With Cloudflare,
start DNS-only for certificate issuance; see the full guide for proxy settings.

Create a GitHub App with homepage equal to the `url` output and user authorization
callback equal to `github_callback`. No repository permissions or installation
are needed. See [login setup](login.md). Store its client ID and secret interactively:

```bash
just aws secret
```

The secret prompt is hidden. A private temporary file is used for the AWS upload,
then removed; the value never enters Terraform or the checkout. Keep your own copy
in a password manager.

## Build and check data on the laptop

Commit the application code you intend to deploy before building and releasing.
For the default data path in this checkout:

```bash
uv sync
just fetch
just build
# Or: just build --repository /path/to/ai-gene-review
just solr-local
just publish
uv run amigo3 serve
```

Check search and enrichment at `http://127.0.0.1:8030`. Stop the app when finished,
but leave Solr running for packaging. Keep the selected build/core unchanged while
packaging. Reserve laptop disk space for the data, a Solr backup and a compressed
release archive, in addition to Docker's image/build storage.

If settings point to another data directory, use `uv run amigo3 --data /path/to/data
fetch` (and `build`, `publish`, `serve`) instead of the default-path shortcuts.
If you already use Docker Solr, its named volume must be made accessible to the
packager; `solr_home` must be a host-readable path, not a container-only path.
Do not start native Solr on the same port as an existing Docker Solr instance.

## Each release: upload and activate

```bash
just aws release
just aws session
```

`release` requires a clean checkout. It builds the committed Git revision for
`linux/amd64`, including on Apple Silicon, or reuses that revision's existing
immutable ECR image. It requests a consistent Solr backup, checks the published
counts, packages the build, and uploads the archive under its SHA256. Initial
image builds can be slow under emulation; later data-only releases reuse the image.

In the SSM session, paste the two commands printed by `release`:

```bash
sudo cloud-init status --wait
sudo amigo3-deploy releases/ARCHIVE_SHA256.tar.gz ARCHIVE_SHA256
```

Use the actual values printed by the helper. The last successful upload is also
recorded in `~/.local/share/amigo3-deploy/preview/latest-release.json`; an upload
receipt does not mean activation succeeded. Activation verifies the release,
restarts services and checks readiness/counts, with a short outage. The installer
attempts to restore the previous release on cutover failure.

Verify HTTPS, approved and unapproved GitHub logins, anonymous API denial, and
search/enrichment at the deployed hostname. To roll back, run
`sudo amigo3-deploy --rollback` in an SSM session. The same S3 archive can be
activated again without rebuilding on your laptop.

For data updates, repeat fetch/build/publish, check locally, then release/activate.
For code updates, commit the code and release/activate; rebuild data when the
change affects the build or schema. Run plan/apply again only for infrastructure
or bootstrap changes, which may replace EC2 and require release reactivation.

Release archives and source Solr backups are retained on the laptop. Remove old
ones deliberately after verification; S3/ECR retention and host cleanup are
described in [operations](deployment.md#operations). Immutable image digests and
release checksums identify the deployed artifacts; a fresh rebuild is not promised
to be byte-identical because upstream sources and container base tags can change.
