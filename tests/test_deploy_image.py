"""What the deploy image is built from: pinned images, and CI's version of uv."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
DOCKERFILE = (ROOT / "deploy/Dockerfile").read_text()


def test_base_images_are_pinned_by_digest():
    stages = re.findall(r"^FROM (\S+)(?: AS (\S+))?$", DOCKERFILE, re.MULTILINE)
    assert len(stages) == len(re.findall(r"^\s*FROM\b", DOCKERFILE, re.MULTILINE | re.IGNORECASE))
    names = {name for _, name in stages}
    images = [image for image, _ in stages if image not in names]
    assert images and all(re.fullmatch(r"[^@]+:[^@]+@sha256:[0-9a-f]{64}", image) for image in images)


def test_nothing_downloaded_is_run_unchecked():
    assert not re.search(r"\b(curl|wget)\b", DOCKERFILE)


def test_uv_is_the_version_ci_uses():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    tested = re.findall(r"uses: astral-sh/setup-uv@.*\n\s+with:\n\s+version: \"([^\"]+)\"", workflow)
    assert len(tested) == workflow.count("astral-sh/setup-uv@")
    assert set(tested) == set(re.findall(r"astral-sh/uv:([^@\s]+)", DOCKERFILE))
