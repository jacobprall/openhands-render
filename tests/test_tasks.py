"""The factory's control flow, with the sandbox-backed tasks replaced by fakes."""

import asyncio

import pytest

from workflows import config, tasks
from workflows.local import LocalContext

ISSUE = {"repo": "acme/widgets", "title": "Fix bug", "task": "Fix it.", "verify": "pytest -q"}


class ScriptedContext:
    """ctx.run that dispatches to scripted fakes by task name and records calls."""

    def __init__(self, **fakes):
        self.fakes = fakes
        self.calls = []

    async def run(self, task, *args):
        self.calls.append((task.name, args))
        fake = self.fakes.get(task.name)
        if fake is None:
            return await LocalContext().run(task, *args)
        result = fake(*args)
        return await result if asyncio.iscoroutine(result) else result


def agent_run(diff, cost=0.5):
    return {"diff": diff, "summary": {"llm_cost_usd": cost}, "cost": {"llm_usd": cost}}


def verdict(ok, output=""):
    return {"ok": ok, "output_tail": output, "cost": {"sandbox_usd_max": 0.01}}


def test_tasks_are_registered():
    assert {t for t in tasks.app._registry.get_task_names()} == {
        "prepare_environment",
        "run_agent",
        "verify",
        "open_pr",
        "factory",
        "factory_many",
    }


async def test_retry_feeds_failure_output_and_prior_diff_back(monkeypatch):
    monkeypatch.setattr(config, "MAX_ATTEMPTS", 3)
    runs = iter([agent_run("diff-1"), agent_run("diff-2")])
    verdicts = iter([verdict(False, "E   assert 1 == 2"), verdict(True)])
    ctx = ScriptedContext(
        prepare_environment=lambda: "snap",
        run_agent=lambda issue, feedback, prior: next(runs),
        verify=lambda issue, diff: next(verdicts),
        open_pr=lambda issue, diff, summary: {"url": "https://github.com/acme/widgets/pull/9"},
    )
    result = await tasks.factory.func(ctx, ISSUE)

    assert result["status"] == "pr_opened"
    assert result["pr_url"].endswith("/pull/9")
    agent_calls = [args for name, args in ctx.calls if name == "run_agent"]
    assert agent_calls[0][1:] == ("", "")
    assert agent_calls[1][1:] == ("E   assert 1 == 2", "diff-1")
    assert ("open_pr", (ISSUE, "diff-2", {"llm_cost_usd": 0.5})) in ctx.calls
    assert result["total_cost"]["llm_usd"] == pytest.approx(1.0)
    assert result["total_cost"]["sandbox_usd_max"] == pytest.approx(0.02)


async def test_gives_up_after_max_attempts_without_a_pr(monkeypatch):
    monkeypatch.setattr(config, "MAX_ATTEMPTS", 2)
    ctx = ScriptedContext(
        prepare_environment=lambda: "snap",
        run_agent=lambda *a: agent_run("diff"),
        verify=lambda *a: verdict(False, "still broken"),
        open_pr=lambda *a: pytest.fail("must not open a PR"),
    )
    result = await tasks.factory.func(ctx, ISSUE)
    assert result["status"] == "failed"
    assert len(result["attempts"]) == 2
    assert result["last_failure"] == "still broken"


async def test_no_changes_stops_early():
    ctx = ScriptedContext(
        prepare_environment=lambda: "snap",
        run_agent=lambda *a: agent_run("  \n"),
        verify=lambda *a: pytest.fail("nothing to verify"),
    )
    result = await tasks.factory.func(ctx, ISSUE)
    assert result["status"] == "no_changes"


async def test_bad_issue_fails_before_spending_anything():
    ctx = ScriptedContext()
    with pytest.raises(ValueError):
        await tasks.factory.func(ctx, {"repo": "acme/widgets"})
    assert ctx.calls == []


async def test_factory_many_bounds_concurrency_and_isolates_failures():
    active = 0
    peak = 0

    async def fake_factory(issue, prepare):
        nonlocal active, peak
        assert prepare is False  # prepared once, up front
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        if issue["title"] == "boom":
            raise RuntimeError("sandbox quota")
        return {"status": "pr_opened", "title": issue["title"]}

    issues = [{**ISSUE, "title": t} for t in ["a", "b", "boom", "c", "d"]]
    ctx = ScriptedContext(prepare_environment=lambda: "snap", factory=fake_factory)
    results = await tasks.factory_many.func(ctx, issues, 2)

    assert peak == 2
    assert [r["status"] for r in results] == ["pr_opened"] * 2 + ["error"] + ["pr_opened"] * 2
    assert "sandbox quota" in results[2]["error"]
    assert [name for name, _ in ctx.calls].count("prepare_environment") == 1


def test_verify_command_is_quoted_and_applies_the_diff():
    issue = tasks.parse_issue({**ISSUE, "verify": "pytest -q -k 'not slow'", "workdir": "pkg"})
    command = tasks.verify_command(issue)
    assert (
        "git clone --quiet --depth 1 --branch main https://github.com/acme/widgets.git" in command
    )
    assert "git apply" in command
    assert "cd pkg" in command
    assert "bash -lc 'pytest -q -k '\"'\"'not slow'\"'\"''" in command


async def test_verify_without_a_command_is_skipped():
    issue = {**ISSUE, "verify": ""}
    result = await tasks.verify.func(LocalContext(), issue, "diff")
    assert result["ok"] and result["skipped"]


def test_llm_env_default_does_not_carry_the_key(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_x")
    monkeypatch.setenv("RENDER_API_KEY", "rnd_x")
    monkeypatch.delenv("LLM_KEY_IN_SANDBOX", raising=False)
    env = tasks._llm_env()
    assert "LLM_API_KEY" not in env
    assert env["LLM_AUTH_MODE"] == "brokered"
    assert env["LLM_MODEL"]
    # The allow-list blocks LiteLLM's price-list fetch; it must use the bundled map.
    assert env["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert "sk-test" not in env.values()
    assert "ghp_x" not in env.values() and "rnd_x" not in env.values()


def test_llm_env_fallback_puts_the_key_in_the_sandbox(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_x")
    monkeypatch.setenv("LLM_KEY_IN_SANDBOX", "true")
    env = tasks._llm_env()
    assert env["LLM_API_KEY"] == "sk-test"
    assert env["LLM_AUTH_MODE"] == "env"
    assert "ghp_x" not in env.values()


def test_pr_body_lists_files_and_cost():
    issue = tasks.parse_issue(ISSUE)
    body = tasks.pr_body(issue, {"files_changed": ["a.py"], "llm_cost_usd": 1.234})
    assert "`a.py`" in body and "$1.23" in body and "pytest -q" in body
