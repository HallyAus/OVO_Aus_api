"""Keep both validator pins updatable by the Docker ecosystem."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("job", "image"),
    [("hacs", "ghcr.io/hacs/action:main"), ("validate", "ghcr.io/home-assistant/hassfest:latest")],
)
def test_validator_uses_dependabot_managed_digest(job, image):
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))["updates"]
    (action,) = [step["uses"][2:] for step in workflow["jobs"][job]["steps"] if step.get("uses", "").startswith("./")]
    # Dependabot can resolve a Docker image under .github but fail when creating the PR.
    assert ".github" not in Path(action).parts
    assert any(
        entry["package-ecosystem"] == "docker" and f"/{action}" in entry["directories"]
        for entry in updates
    )
    metadata = yaml.safe_load((ROOT / action / "action.yml").read_text(encoding="utf-8"))
    assert metadata["runs"] == {"using": "docker", "image": "Dockerfile"}
    dockerfile = (ROOT / action / "Dockerfile").read_text(encoding="utf-8").strip()
    assert re.fullmatch(rf"FROM {re.escape(image)}@sha256:[0-9a-f]{{64}}", dockerfile)
