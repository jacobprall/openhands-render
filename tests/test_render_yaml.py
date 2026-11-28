from pathlib import Path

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


def test_example_issues_parse():
    import json

    from workflows.issues import parse_issue

    files = sorted((ROOT / "examples" / "issues").glob("*.json"))
    assert files
    for path in files:
        parse_issue(json.loads(path.read_text()))
