from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_blueprint_defines_one_python_workflow():
    blueprint = yaml.safe_load((ROOT / "render.yaml").read_text())
    [service] = blueprint["services"]
    assert service["type"] == "workflow"
    assert service["runtime"] == "python"
    assert service["region"] == "oregon"
    assert service["startCommand"] == "python -m workflows.main"


def test_secrets_are_prompted_not_committed():
    [service] = yaml.safe_load((ROOT / "render.yaml").read_text())["services"]
    env = {v["key"]: v for v in service["envVars"]}
    for secret in ("RENDER_API_KEY", "RENDER_WORKSPACE_ID", "GITHUB_TOKEN", "LLM_API_KEY"):
        assert env[secret] == {"key": secret, "sync": False}


def test_env_example_covers_every_blueprint_key():
    [service] = yaml.safe_load((ROOT / "render.yaml").read_text())["services"]
    example = (ROOT / ".env.example").read_text()
    for var in service["envVars"]:
        assert var["key"] in example


def test_example_issues_parse(monkeypatch):
    import json

    from workflows.issues import parse_issue

    files = sorted((ROOT / "examples" / "issues").glob("*.json"))
    assert files
    monkeypatch.delenv("TARGET_REPO", raising=False)
    for path in files:
        data = json.loads(path.read_text())
        assert "repo" not in data  # left blank; the user chooses the target
        with pytest.raises(ValueError, match="TARGET_REPO"):
            parse_issue(data)
        monkeypatch.setenv("TARGET_REPO", "acme/widgets")
        issue = parse_issue(data)
        assert issue.repo == "acme/widgets"
        monkeypatch.delenv("TARGET_REPO")


def test_blueprint_comments_describe_brokering():
    text = (ROOT / "render.yaml").read_text()
    preamble = text.split("- key: LLM_API_KEY", 1)[0]
    assert "brokered" in preamble.lower()
    assert "never enters a sandbox" in preamble.lower()
    assert "Passed into agent sandboxes" not in preamble
