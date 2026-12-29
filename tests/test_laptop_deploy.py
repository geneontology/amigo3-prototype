"""Exercise laptop orchestration without cloud writes or container builds."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_release import release


def test_model_secret_import_preserves_oauth_and_writes_only_reference(laptop, tmp_path, monkeypatch):
    deployment = laptop.Deployment(tmp_path / "private")
    deployment.home.mkdir()
    deployment.cfg = {"profile": "test"}
    monkeypatch.setenv("GO_ANTHROPIC_API_KEY", "test-model-key")
    monkeypatch.setattr(deployment, "outputs", lambda: {"github_secret_arn": "test-secret"})
    uploaded = []

    def aws(*args, **kwargs):
        if args[1] == "get-secret-value":
            return SimpleNamespace(
                stdout=json.dumps({"github_client_id": "client", "github_client_secret": "oauth"})
            )
        path = Path(args[args.index("--secret-string") + 1].removeprefix("file://"))
        assert path.stat().st_mode & 0o777 == 0o600
        uploaded.append(json.loads(path.read_text()))
        return SimpleNamespace(stdout="{}")

    monkeypatch.setattr(deployment, "aws", aws)
    deployment.chat_secret()
    assert uploaded == [
        {"github_client_id": "client", "github_client_secret": "oauth", "anthropic_api_key": "test-model-key"}
    ]
    assert "test-model-key" not in deployment.config_path.read_text()
    assert list(deployment.home.iterdir()) == [deployment.config_path]


@pytest.fixture
def laptop(monkeypatch):
    monkeypatch.setitem(sys.modules, "release", release)
    spec = importlib.util.spec_from_file_location("laptop", Path(__file__).parents[1] / "deploy/laptop.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    previous_mask = os.umask(0o077)
    try:
        yield module
    finally:
        os.umask(previous_mask)


@pytest.fixture
def deployment(laptop, tmp_path):
    home = tmp_path / "private"
    home.mkdir()
    laptop.write_json(
        home / "settings.json",
        {
            "account_id": "123456789012",
            "profile": "example",
            "terraform": {"region": "us-east-1", "hostname": "amigo.example.org", "github_user_ids": [123]},
            "data": str(tmp_path / "data"),
            "solr_home": str(tmp_path / "solr"),
            "solr_url": "http://localhost:8987/solr",
        },
    )
    obj = laptop.Deployment(home)
    obj.load()
    return obj


def test_account_mismatch_stops_before_mutation(laptop, deployment, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["laptop.py", "--home", str(deployment.home), "plan"])
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout="999999999999\n")

    monkeypatch.setattr(laptop, "run", run)
    with pytest.raises(ValueError, match="different account"):
        laptop.main()
    assert len(calls) == 1
    assert "get-caller-identity" in calls[0]
    assert not deployment.infra.exists()


def test_excludes_ambient_credentials_and_state_overrides(deployment, monkeypatch):
    for key in (
        "AWS_ACCESS_KEY_ID",
        "AWS_ACCESS_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SECRET_KEY",
        "AWS_SESSION_TOKEN",
        "TF_DATA_DIR",
        "TF_WORKSPACE",
        "TF_CLI_ARGS",
        "TF_VAR_hostname",
    ):
        monkeypatch.setenv(key, "wrong")
    monkeypatch.setenv("AWS_PROFILE", "wrong")
    deployment.load()
    assert deployment.env["AWS_PROFILE"] == "example"
    assert "AWS_ACCESS_KEY_ID" not in deployment.env
    assert "AWS_ACCESS_KEY" not in deployment.env
    assert "AWS_SECRET_ACCESS_KEY" not in deployment.env
    assert "AWS_SECRET_KEY" not in deployment.env
    assert "AWS_SESSION_TOKEN" not in deployment.env
    assert not any(key.startswith("TF_") for key in deployment.env)


def test_refuses_settings_inside_checkout(laptop):
    with pytest.raises(ValueError, match="outside"):
        laptop.Deployment(laptop.ROOT / ".private")


def test_plan_preserves_state_and_invalidates_stale_plan(laptop, deployment, monkeypatch):
    deployment.infra.mkdir()
    state = deployment.infra / "terraform.tfstate"
    state.write_text("existing state")
    saved = deployment.home / "preview.tfplan"
    saved.write_text("stale plan")

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "terraform init")

    monkeypatch.setattr(deployment, "tf", fail)
    with pytest.raises(subprocess.CalledProcessError):
        deployment.plan()
    assert state.read_text() == "existing state"
    assert not saved.exists()
    assert (deployment.home / "deploy/deploy.py").is_file()
    assert (deployment.infra / "main.tf").is_file()
    assert not (deployment.infra / "terraform.tfvars.example").exists()
    override = json.loads((deployment.infra / "account_override.tf.json").read_text())
    assert override["provider"]["aws"]["allowed_account_ids"] == ["123456789012"]
    assert override["provider"]["aws"]["profile"] == "example"
    assert deployment.config_path.stat().st_mode & 0o777 == 0o600


def test_apply_uses_reviewed_plan_without_resync(laptop, deployment, monkeypatch):
    saved = deployment.home / "preview.tfplan"
    saved.write_text("reviewed plan")
    monkeypatch.setattr(sys, "argv", ["laptop.py", "--home", str(deployment.home), "apply"])
    monkeypatch.setattr(laptop.Deployment, "check_account", lambda self: None)
    calls = []
    monkeypatch.setattr(laptop.Deployment, "tf", lambda self, *args: calls.append(args))
    laptop.main()
    assert calls == [("apply", str(saved))]
    assert not saved.exists()
    assert not deployment.infra.exists()


@pytest.mark.parametrize("upload_fails", [False, True])
@pytest.mark.parametrize("existing_image", [False, True])
def test_image_and_upload_workflow(laptop, deployment, monkeypatch, upload_fails, existing_image):
    data = Path(deployment.cfg["data"])
    data.mkdir()
    core = Path(deployment.cfg["solr_home"]) / "amigo3_0123456789abcdef"
    core.mkdir(parents=True)
    laptop.write_json(data / "published.json", {"core": core.name, "build_id": "0123456789abcdef"})
    monkeypatch.setattr(
        deployment,
        "outputs",
        lambda: {
            "image_repository": "example.invalid/app",
            "release_bucket": "example-bucket",
            "url": "https://amigo.example.org",
        },
    )

    commands = []

    def run(args, **kwargs):
        commands.append(args)
        if args[0] == "docker":
            assert not existing_image
            if args[1] == "login":
                assert kwargs["input"] == "test-token"
            else:
                assert args[1:5] == ["buildx", "build", "--platform", "linux/amd64"]
                assert args[-2:] == ["--push", "-"]
                assert kwargs["stdin"].read() == b"committed context"
            return SimpleNamespace(stdout="")
        if args[1] == "archive":
            kwargs["stdout"].write(b"committed context")
            return SimpleNamespace(stdout="")
        return SimpleNamespace(stdout="" if args[1] == "status" else "a" * 40)

    monkeypatch.setattr(laptop, "run", run)
    calls = []

    def aws(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("s3", "cp"):
            if upload_fails:
                raise subprocess.CalledProcessError(1, "aws s3 cp")
            return SimpleNamespace(stdout="")
        if args[:2] == ("ecr", "get-login-password"):
            return SimpleNamespace(stdout="test-token")
        assert args[:2] == ("ecr", "batch-get-image")
        if len(calls) == 1 and not existing_image:
            return SimpleNamespace(
                stdout=json.dumps({"images": [], "failures": [{"failureCode": "ImageNotFound"}]})
            )
        return SimpleNamespace(
            stdout=json.dumps({"images": [{"imageId": {"imageDigest": "sha256:" + "b" * 64}}]})
        )

    monkeypatch.setattr(deployment, "aws", aws)

    def package(data, selected_core, url, image, archive, revision, config):
        assert selected_core == core
        assert image == "example.invalid/app@sha256:" + "b" * 64
        archive.write_bytes(b"test release")

    monkeypatch.setattr(laptop, "package", package)
    if upload_fails:
        with pytest.raises(subprocess.CalledProcessError):
            deployment.release()
        assert not (deployment.home / "latest-release.json").exists()
    else:
        deployment.release()
        receipt = json.loads((deployment.home / "latest-release.json").read_text())
        assert receipt["revision"] == "a" * 40
        assert receipt["sha256"] == laptop.sha256(receipt["archive"])
        assert calls[-1][-1] == "s3://example-bucket/" + receipt["key"]
    assert any(command[0] == "docker" for command in commands) != existing_image
