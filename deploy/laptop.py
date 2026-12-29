"""Laptop-to-EC2 workflow. Personal configuration and Terraform state stay outside Git."""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from release import package, sha256

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, text=True, **kwargs)


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")
    path.chmod(0o600)


class Deployment:
    def __init__(self, home):
        self.home = home.expanduser().resolve()
        if self.home.is_relative_to(ROOT):
            raise ValueError("Deployment directory must be outside this repository")
        self.config_path = self.home / "settings.json"
        self.infra = self.home / "terraform"

    def load(self):
        self.cfg = json.loads(self.config_path.read_text())
        # A named profile must not be silently overridden by ambient credentials,
        # Terraform variables, workspace selection, or alternate state directories.
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("TF_")
            and key
            not in {
                "AWS_ACCESS_KEY_ID",
                "AWS_ACCESS_KEY",
                "AWS_SECRET_ACCESS_KEY",
                "AWS_SECRET_KEY",
                "AWS_SESSION_TOKEN",
                "AWS_SECURITY_TOKEN",
                "AWS_DEFAULT_PROFILE",
                "AWS_ROLE_ARN",
                "AWS_WEB_IDENTITY_TOKEN_FILE",
                "AWS_ROLE_SESSION_NAME",
            }
        }
        self.env.update(
            AWS_PROFILE=self.cfg["profile"],
            AWS_REGION=self.cfg["terraform"]["region"],
            AWS_DEFAULT_REGION=self.cfg["terraform"]["region"],
            AWS_PAGER="",
        )

    def aws(self, *args, capture=True, **kwargs):
        return run(
            ["aws", "--profile", self.cfg["profile"], "--region", self.cfg["terraform"]["region"], *args],
            env=self.env,
            capture_output=capture,
            **kwargs,
        )

    def check_account(self):
        account = self.aws(
            "sts", "get-caller-identity", "--query", "Account", "--output", "text"
        ).stdout.strip()
        if account != self.cfg["account_id"]:
            raise ValueError("AWS profile resolves to a different account; fix settings.json or AWS login")
        print("AWS account matches the private deployment settings.", flush=True)

    def tf(self, *args, capture=False):
        return run(["terraform", f"-chdir={self.infra}", *args], env=self.env, capture_output=capture)

    def outputs(self):
        return {
            key: item["value"]
            for key, item in json.loads(self.tf("output", "-json", capture=True).stdout).items()
        }

    def plan(self):
        # Snapshot only source files. Never copy checkout-local state or tfvars.
        # Keep this stable directory across worktrees and application revisions.
        self.infra.mkdir(exist_ok=True)
        for old in [*self.infra.glob("*.tf"), *self.infra.glob("*.tftpl")]:
            old.unlink()
        for pattern in ("*.tf", "*.tftpl", ".terraform.lock.hcl"):
            for source in (ROOT / "terraform").glob(pattern):
                shutil.copyfile(source, self.infra / source.name)
        runtime = self.home / "deploy"
        runtime.mkdir(exist_ok=True)
        for name in ("compose.yaml", "deploy.py", "release.py"):
            shutil.copyfile(ROOT / "deploy" / name, runtime / name)
        write_json(self.infra / "terraform.tfvars.json", self.cfg["terraform"])
        write_json(
            self.infra / "account_override.tf.json",
            {
                "provider": {
                    "aws": {"profile": self.cfg["profile"], "allowed_account_ids": [self.cfg["account_id"]]}
                }
            },
        )
        plan = self.home / "preview.tfplan"
        plan.unlink(missing_ok=True)  # Failed planning must not leave an older plan to apply.
        self.tf("init", "-input=false", "-lockfile=readonly")
        self.tf("plan", "-input=false", f"-out={plan}")
        print("Review the plan above; apply it with: just aws apply")

    def secret(self):
        outputs = self.outputs()
        client_id = input("GitHub App client ID: ").strip()
        client_secret = getpass.getpass("GitHub App client secret: ").strip()
        if not client_id or not client_secret:
            raise ValueError("Both GitHub App credentials are required")
        with tempfile.TemporaryDirectory(dir=self.home) as directory:
            path = Path(directory) / "github.json"
            # Preserve an optional hosted-model credential when rotating OAuth.
            try:
                current = json.loads(
                    self.aws(
                        "secretsmanager",
                        "get-secret-value",
                        "--secret-id",
                        outputs["github_secret_arn"],
                        "--query",
                        "SecretString",
                        "--output",
                        "text",
                    ).stdout
                )
            except subprocess.CalledProcessError as error:
                if "ResourceNotFoundException" not in (error.stderr or ""):
                    raise
                current = {}
            current.update(github_client_id=client_id, github_client_secret=client_secret)
            write_json(path, current)
            self.aws(
                "secretsmanager",
                "put-secret-value",
                "--secret-id",
                outputs["github_secret_arn"],
                "--secret-string",
                f"file://{path}",
            )
        print("GitHub credential stored in Secrets Manager.")

    def chat_secret(self):
        """Import the existing local key without echoing it or writing repo config."""
        outputs = self.outputs()
        key = os.environ.get("GO_ANTHROPIC_API_KEY") or getpass.getpass("Anthropic API key: ").strip()
        if not key or not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
            raise ValueError("Supply a nonempty single-line Anthropic API key")
        current = json.loads(
            self.aws(
                "secretsmanager",
                "get-secret-value",
                "--secret-id",
                outputs["github_secret_arn"],
                "--query",
                "SecretString",
                "--output",
                "text",
            ).stdout
        )
        current["anthropic_api_key"] = key
        with tempfile.TemporaryDirectory(dir=self.home) as directory:
            path = Path(directory) / "credentials.json"
            write_json(path, current)
            self.aws(
                "secretsmanager",
                "put-secret-value",
                "--secret-id",
                outputs["github_secret_arn"],
                "--secret-string",
                f"file://{path}",
            )
        self.cfg.setdefault("chat", {})["secret_arn"] = outputs["github_secret_arn"]
        write_json(self.config_path, self.cfg)
        print("Model key stored in Secrets Manager; private settings contain only its reference.")

    def chat_configure(self):
        """Stage policy/runtime without rebuilding infrastructure or exposing the key."""
        from amigo3.chat_access import read_policy
        from amigo3.hosted_chat import PRICES, HostedConfig

        read_policy(self.home / "chat-policy.json")
        runtime = HostedConfig.model_validate_json((self.home / "hosted-chat.json").read_text())
        if runtime.model not in PRICES or str(runtime.ledger) != "/var/lib/amigo3/chat/spend.sqlite":
            raise ValueError("Use a reviewed model and the standard persistent hosted ledger path")
        payload = {
            name: base64.b64encode(path.read_bytes()).decode()
            for name, path in {
                "compose": ROOT / "deploy/compose.yaml",
                "installer": ROOT / "deploy/deploy.py",
                "policy": self.home / "chat-policy.json",
                "hosted": self.home / "hosted-chat.json",
            }.items()
        }
        payload["initialize_ledger"] = not self.cfg.get("chat", {}).get("ledger_initialized", False)
        script = (ROOT / "deploy/chat_setup.py").read_text().split('if __name__ == "__main__":')[0]
        script += "\nstage(" + repr(payload) + ")\n"
        instance = self.outputs()["instance_id"]
        result = json.loads(
            self.aws(
                "ssm",
                "send-command",
                "--document-name",
                "AWS-RunShellScript",
                "--instance-ids",
                instance,
                "--parameters",
                json.dumps(
                    {
                        "commands": ["python3 - <<'CHATSETUP'\n" + script + "CHATSETUP"],
                        "executionTimeout": ["120"],
                    }
                ),
                "--output",
                "json",
            ).stdout
        )
        command = result["Command"]["CommandId"]
        print(f"Staging hosted chat through SSM: {command}", flush=True)
        for _ in range(60):
            time.sleep(2)
            try:
                result = json.loads(
                    self.aws(
                        "ssm",
                        "get-command-invocation",
                        "--command-id",
                        command,
                        "--instance-id",
                        instance,
                        "--output",
                        "json",
                    ).stdout
                )
            except subprocess.CalledProcessError as error:
                if "InvocationDoesNotExist" in (error.stderr or ""):
                    continue
                raise
            if result["Status"] in {"Pending", "InProgress", "Delayed"}:
                continue
            if result["Status"] != "Success":
                raise ValueError("Chat setup failed: " + result.get("StandardErrorContent", result["Status"]))
            self.cfg.setdefault("chat", {})["ledger_initialized"] = True
            write_json(self.config_path, self.cfg)
            print(result["StandardOutputContent"])
            return
        raise ValueError(f"Chat setup still pending; check SSM command {command} before continuing")

    def release(self):
        data = Path(self.cfg["data"])
        receipt = json.loads((data / "published.json").read_text())
        core = Path(self.cfg["solr_home"]) / receipt["core"]
        if not core.is_dir():
            raise ValueError(f"Published Solr core is not accessible at {core}")
        if run(
            ["git", "status", "--porcelain", "--untracked-files=normal"], cwd=ROOT, capture_output=True
        ).stdout:
            raise ValueError(
                "Commit or stash source changes before releasing; the image is built from Git HEAD"
            )
        revision = run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True).stdout.strip()
        outputs = self.outputs()
        repository = outputs["image_repository"]
        registry, name = repository.split("/", 1)
        # BatchGetImage reports a missing immutable tag without treating service or
        # authorization failures as a reason to rebuild.
        result = json.loads(
            self.aws(
                "ecr",
                "batch-get-image",
                "--repository-name",
                name,
                "--image-ids",
                f"imageTag={revision}",
                "--output",
                "json",
            ).stdout
        )
        if not result["images"]:
            if any(item["failureCode"] != "ImageNotFound" for item in result.get("failures", [])):
                raise ValueError(f"ECR image lookup failed: {result['failures']}")
            token = self.aws("ecr", "get-login-password").stdout
            run(["docker", "login", "--username", "AWS", "--password-stdin", registry], input=token)
            # Stream a committed context so ignored local files cannot enter the image.
            with tempfile.TemporaryFile() as context:
                run(["git", "archive", "--format=tar", revision], cwd=ROOT, stdout=context)
                context.seek(0)
                run(
                    [
                        "docker",
                        "buildx",
                        "build",
                        "--platform",
                        "linux/amd64",
                        "-f",
                        "deploy/Dockerfile",
                        "-t",
                        f"{repository}:{revision}",
                        "--push",
                        "-",
                    ],
                    stdin=context,
                )
            result = json.loads(
                self.aws(
                    "ecr",
                    "batch-get-image",
                    "--repository-name",
                    name,
                    "--image-ids",
                    f"imageTag={revision}",
                    "--output",
                    "json",
                ).stdout
            )
        if not result["images"]:
            raise ValueError("Pushed image is not yet available from ECR; retry release")
        image = repository + "@" + result["images"][0]["imageId"]["imageDigest"]
        releases = self.home / "releases"
        releases.mkdir(exist_ok=True)
        archive = releases / f"{receipt['build_id']}-{uuid.uuid4().hex[:12]}.tar.gz"
        package(data, core, self.cfg["solr_url"], image, archive, revision, self.cfg.get("solr_config"))
        checksum = sha256(archive)
        key = f"releases/{checksum}.tar.gz"
        self.aws("s3", "cp", str(archive), f"s3://{outputs['release_bucket']}/{key}", capture=False)
        write_json(
            self.home / "latest-release.json",
            {
                "key": key,
                "sha256": checksum,
                "image": image,
                "revision": revision,
                "build_id": receipt["build_id"],
                "archive": str(archive),
            },
        )
        print(
            "\nRelease uploaded. Run `just aws session`, then on EC2:\n"
            "sudo cloud-init status --wait\n"
            f"sudo amigo3-deploy {key} {checksum}\n\nSite: {outputs['url']}"
        )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path.home() / ".local/share/amigo3-deploy/preview")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create private laptop settings; no AWS calls")
    init.add_argument("--profile", required=True)
    init.add_argument("--account", required=True)
    address = init.add_mutually_exclusive_group(required=True)
    address.add_argument("--hostname")
    address.add_argument("--ip", action="store_true", help="Use the allocated Elastic IP with HTTPS")
    init.add_argument("--github-id", type=int, action="append", required=True)
    init.add_argument("--region", default="us-east-1")
    init.add_argument("--name", default="amigo3-preview")
    init.add_argument("--data", type=Path, default=ROOT / "data")
    init.add_argument("--solr-home", type=Path, default=ROOT / ".runtime/solr-9.9.0-slim/server/solr")
    for command in (
        "doctor",
        "plan",
        "apply",
        "outputs",
        "secret",
        "chat-secret",
        "chat-configure",
        "release",
        "session",
    ):
        commands.add_parser(command)
    args = parser.parse_args()
    deployment = Deployment(args.home)
    if args.command == "init":
        if deployment.config_path.exists():
            raise ValueError("Settings already exist; edit settings.json instead of reinitializing")
        if not re.fullmatch(r"[0-9]{12}", args.account):
            raise ValueError("Expected a 12-digit AWS account ID")
        deployment.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        deployment.home.chmod(0o700)
        write_json(
            deployment.config_path,
            {
                "profile": args.profile,
                "account_id": args.account,
                "data": str(args.data.expanduser().resolve()),
                "solr_home": str(args.solr_home.expanduser().resolve()),
                "solr_url": "http://127.0.0.1:8987/solr",
                "terraform": {
                    "region": args.region,
                    "name": args.name,
                    "hostname": args.hostname or "",
                    "github_user_ids": args.github_id,
                    "site_access": "private",
                    "instance_type": "t3.large",
                    "disk_gb": 100,
                },
            },
        )
        print(f"Private settings: {deployment.config_path}")
        return
    deployment.load()
    deployment.check_account()
    if args.command == "doctor":
        missing = []
        for binary in ("terraform", "docker", "git", "session-manager-plugin"):
            location = shutil.which(binary)
            print(f"{binary}: {location or 'MISSING'}")
            if not location:
                missing.append(binary)
        print(f"Private settings/state directory: {deployment.home}")
        if missing:
            raise ValueError("Install the missing tools: " + ", ".join(missing))
        run(["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"])
        run(["docker", "buildx", "version"])
    elif args.command == "apply":
        deployment.tf("apply", str(deployment.home / "preview.tfplan"))
        (deployment.home / "preview.tfplan").unlink()
    elif args.command == "outputs":
        print(json.dumps(deployment.outputs(), indent=2))
    elif args.command == "session":
        deployment.aws("ssm", "start-session", "--target", deployment.outputs()["instance_id"], capture=False)
    else:
        getattr(deployment, args.command.replace("-", "_"))()


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        # Captured AWS errors remain useful; never print subprocess input (secrets).
        print(error.stderr or f"Command failed: {shlex.join(map(str, error.cmd))}", file=sys.stderr)
        sys.exit(1)
    except (ValueError, FileNotFoundError) as error:
        sys.exit(str(error))
