"""sandbox/runner.py, minus the OpenHands call, against a real local git repo."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("runner", ROOT / "sandbox" / "runner.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def sh(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origin"
    repo.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=repo)
    (repo / "app.py").write_text("print('hi')\n")
    sh("git", "add", ".", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=repo)
    return repo


@pytest.fixture
def work(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(runner, "WORK", work)
    monkeypatch.setattr(runner, "REPO", work / "repo")
    monkeypatch.setattr(runner, "OUT", work / "out")
    return work


def job(origin, **extra):
    return {
        "title": "Fix it",
        "task": "Make app.py say bye.",
        "base": "main",
        "clone_url": f"file://{origin}",
        "workdir": "pkg",
        "verify": "pytest -q",
        **extra,
    }


def test_prompt_mentions_task_workdir_and_checks(origin):
    prompt = runner.build_prompt(job(origin))
    assert "Make app.py say bye." in prompt
    assert "`pkg`" in prompt
    assert "cd pkg && pytest -q" in prompt
    assert "Previous attempt" not in prompt


def test_prompt_carries_verify_feedback(origin):
    prompt = runner.build_prompt(job(origin, feedback="AssertionError: 1 != 2"))
    assert "Previous attempt failed verification" in prompt
    assert "AssertionError: 1 != 2" in prompt


def test_main_writes_diff_and_summary(origin, work, monkeypatch):
    def fake_agent(_job):
        (runner.REPO / "app.py").write_text("print('bye')\n")
        (runner.REPO / "new.py").write_text("x = 1\n")
        (runner.REPO / ".openhands").mkdir()
        (runner.REPO / ".openhands" / "state.json").write_text("{}")
        return {"status": "finished", "llm_cost_usd": 0.42, "final_message": "done"}

    monkeypatch.setattr(runner, "run_agent", fake_agent)
    (work / "job.json").write_text(json.dumps(job(origin)))
    assert runner.main(str(work / "job.json")) == 0

    diff = (work / "out" / "diff.patch").read_text()
    assert "+print('bye')" in diff and "new.py" in diff
    assert ".openhands" not in diff
    summary = json.loads((work / "out" / "summary.json").read_text())
    assert summary["status"] == "finished"
    assert summary["llm_cost_usd"] == 0.42
    assert sorted(summary["files_changed"]) == ["app.py", "new.py"]

    # The diff applies cleanly to a fresh clone: that's what verify and open_pr do.
    check = work.parent / "check"
    sh("git", "clone", "-q", f"file://{origin}", str(check), cwd=work.parent)
    sh("git", "apply", str(work / "out" / "diff.patch"), cwd=check)
    assert (check / "app.py").read_text() == "print('bye')\n"


def test_retry_starts_from_the_prior_diff(origin, work, monkeypatch):
    (work / "prior.patch").write_text(
        "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"
        "@@ -1 +1 @@\n-print('hi')\n+print('half')\n"
    )
    seen = {}

    def fake_agent(_job):
        seen["content"] = (runner.REPO / "app.py").read_text()
        return {"status": "finished", "llm_cost_usd": 0.0}

    monkeypatch.setattr(runner, "run_agent", fake_agent)
    (work / "job.json").write_text(json.dumps(job(origin)))
    runner.main(str(work / "job.json"))
    assert seen["content"] == "print('half')\n"
    assert "+print('half')" in (work / "out" / "diff.patch").read_text()


def test_agent_crash_still_reports(origin, work, monkeypatch):
    def boom(_job):
        raise RuntimeError("LLM said no")

    monkeypatch.setattr(runner, "run_agent", boom)
    (work / "job.json").write_text(json.dumps(job(origin)))
    assert runner.main(str(work / "job.json")) == 1
    summary = json.loads((work / "out" / "summary.json").read_text())
    assert "LLM said no" in summary["error"]
    assert summary["diff_bytes"] == 0


def test_resolved_llm_key_is_a_placeholder_when_brokered(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert runner.resolved_llm_key() == "brokered"
    monkeypatch.setenv("LLM_API_KEY", "sk-real")
    assert runner.resolved_llm_key() == "sk-real"
