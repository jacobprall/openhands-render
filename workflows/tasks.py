"""Workflow tasks: run_agent, verify, open_pr, and the factory that chains them.

    factory_many            fan out over many issues, bounded concurrency
    └── factory             one issue, up to MAX_ATTEMPTS
        ├── run_agent       OpenHands in a sandbox → diff + summary
        ├── verify          tests in a fresh sandbox → ok / failure output
        └── open_pr         push branch + pull request, on the workflow host

Each task runs on its own Workflows instance with its own timeout and retries.
Results travel between tasks as JSON, so every argument and return value here
is a plain dict or string.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import tempfile
from pathlib import Path

from render import RenderAsync, Retry, TaskContext, Workflows

from workflows import config, github
from workflows.credentials import ensure_llm_credential
from workflows.issues import Issue, parse_issue
from workflows.sandbox import Sandbox, ensure_snapshot

log = logging.getLogger(__name__)

RUNNER = Path(__file__).resolve().parent.parent / "sandbox" / "runner.py"
W = config.WORK_DIR

app = Workflows(
    default_retry=Retry(max_retries=2, wait_duration_ms=5_000, backoff_scaling=2.0),
    default_timeout=1_800,
)


@app.task(timeout_seconds=1_800)
async def prepare_environment(ctx: TaskContext) -> str:
    """Build the sandbox snapshot and set up LLM key brokering, if needed."""
    client = RenderAsync()
    await ensure_llm_credential(client, rotate=True)
    return await ensure_snapshot(client)


# Agent runs cost tokens, so Workflows retries them once, for infrastructure
# failures only. Failed verification is retried by factory, with feedback.
@app.task(
    timeout_seconds=config.AGENT_SANDBOX_TIMEOUT_SECONDS + 600,
    retry=Retry(max_retries=1, wait_duration_ms=10_000),
)
async def run_agent(
    ctx: TaskContext, issue: dict, feedback: str = "", prior_diff: str = ""
) -> dict:
    """Run OpenHands on one issue in a new sandbox. Returns the diff and a summary."""
    spec = parse_issue(issue)
    client = RenderAsync()
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        job = {
            **spec.to_dict(),
            "clone_url": spec.clone_url,
            "feedback": feedback,
            "max_iterations": config.MAX_ITERATIONS,
            "max_budget_usd": config.MAX_BUDGET_USD,
        }
        (tmpdir / "job.json").write_text(json.dumps(job))
        (tmpdir / "prior.patch").write_text(prior_diff)
        if spec.private:
            # The host clones with its token; the copy that goes in has no credentials.
            github.clone(spec.repo, spec.base, tmpdir / "repo", github.token())

        await ensure_llm_credential(client, rotate=False)
        box = await Sandbox.create(
            client,
            name=f"openhands-{spec.id}"[:64],
            egress=config.agent_egress(),
            # Default: the LLM key is brokered onto outbound requests and is
            # not in this env. LLM_KEY_IN_SANDBOX=true puts it here instead.
            # Nothing else is: no Render key, no GitHub token.
            env=_llm_env(),
            timeout_seconds=config.AGENT_SANDBOX_TIMEOUT_SECONDS,
        )
        async with box:
            await box.exec(f"mkdir -p {W}/out")
            await box.copy_to(RUNNER, f"{W}/runner.py")
            await box.copy_to(tmpdir / "job.json", f"{W}/job.json")
            await box.copy_to(tmpdir / "prior.patch", f"{W}/prior.patch")
            if spec.private:
                await box.copy_to(tmpdir / "repo", f"{W}/repo")
            limit = config.AGENT_SANDBOX_TIMEOUT_SECONDS - 120
            result = await box.exec(
                f"cd {W} && timeout -k 30 {limit} {config.SANDBOX_PYTHON} runner.py job.json"
            )
            try:
                await box.copy_from(f"{W}/out/summary.json", tmpdir / "summary.json")
                await box.copy_from(f"{W}/out/diff.patch", tmpdir / "diff.patch")
            except Exception as exc:
                raise RuntimeError(
                    f"runner produced no output (exit {result.exit_code}):\n{result.tail()}"
                ) from exc
            sandbox_seconds = box.elapsed_seconds

        summary = json.loads((tmpdir / "summary.json").read_text())
        diff = (tmpdir / "diff.patch").read_text()

    if len(diff.encode()) > config.MAX_DIFF_BYTES:
        raise ValueError(f"diff is {len(diff.encode())} bytes, over MAX_DIFF_BYTES")
    cost = {
        "llm_usd": summary.get("llm_cost_usd", 0.0),
        "sandbox_usd_max": config.estimate_sandbox_cost(config.SANDBOX_PLAN, sandbox_seconds),
        "sandbox_seconds": round(sandbox_seconds, 1),
    }
    log_cost("run_agent", spec, cost, status=summary.get("status"))
    return {"diff": diff, "summary": summary, "cost": cost, "exit_code": result.exit_code}


@app.task(timeout_seconds=config.VERIFY_SANDBOX_TIMEOUT_SECONDS + 300)
async def verify(ctx: TaskContext, issue: dict, diff: str) -> dict:
    """Apply the diff to a clean checkout in a fresh sandbox and run the checks.

    The verify sandbox gets no secrets and no route to the LLM provider. The
    agent never sees it, so it can't tamper with how its work is judged.
    """
    spec = parse_issue(issue)
    if not spec.verify:
        return {"ok": True, "skipped": True, "exit_code": 0, "output_tail": "", "cost": _no_cost()}

    client = RenderAsync()
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        (tmpdir / "change.patch").write_text(diff)
        if spec.private:
            github.clone(spec.repo, spec.base, tmpdir / "repo", github.token())
        box = await Sandbox.create(
            client,
            name=f"verify-{spec.id}"[:64],
            egress=config.verify_egress(),
            timeout_seconds=config.VERIFY_SANDBOX_TIMEOUT_SECONDS,
        )
        async with box:
            await box.exec(f"mkdir -p {W}")
            await box.copy_to(tmpdir / "change.patch", f"{W}/change.patch")
            if spec.private:
                await box.copy_to(tmpdir / "repo", f"{W}/repo")
            result = await box.exec(verify_command(spec))
            sandbox_seconds = box.elapsed_seconds

    cost = {
        "llm_usd": 0.0,
        "sandbox_usd_max": config.estimate_sandbox_cost(config.SANDBOX_PLAN, sandbox_seconds),
        "sandbox_seconds": round(sandbox_seconds, 1),
    }
    log_cost("verify", spec, cost, status="passed" if result.ok else "failed")
    return {
        "ok": result.ok,
        "skipped": False,
        "exit_code": result.exit_code,
        "output_tail": result.tail(),
        "cost": cost,
    }


@app.task(timeout_seconds=600)
async def open_pr(ctx: TaskContext, issue: dict, diff: str, summary: dict) -> dict:
    """Push the agent's branch and open (or update) its pull request.

    This is the only task that touches GITHUB_TOKEN, and it runs on the
    workflow host. Nothing in a sandbox can push.
    """
    spec = parse_issue(issue)
    allow = os.environ.get("ALLOW_WORKFLOW_CHANGES", "").lower() == "true"
    github.check_diff_policy(diff, allow_workflow_changes=allow)
    gh_token = github.token()
    with tempfile.TemporaryDirectory() as tmp:
        await asyncio.to_thread(
            github.push_branch,
            spec.repo,
            spec.base,
            spec.branch,
            diff,
            f"{spec.title}\n\nGenerated by OpenHands on Render.",
            Path(tmp),
            gh_token,
        )
    url = await github.open_or_update_pr(
        spec.repo,
        spec.base,
        spec.branch,
        f"OpenHands: {spec.title}",
        pr_body(spec, summary),
        gh_token,
    )
    log.info("pull request: %s", url)
    return {"url": url, "branch": spec.branch}


# The factory decides when to retry, so Workflows must not re-run it on top.
@app.task(timeout_seconds=6 * 3_600, retry=Retry(max_retries=0, wait_duration_ms=1_000))
async def factory(ctx: TaskContext, issue: dict, prepare: bool = True) -> dict:
    """One issue end to end: agent → verify → retry with failure output → PR."""
    spec = parse_issue(issue)
    if prepare:
        await ctx.run(prepare_environment)

    attempts: list[dict] = []
    feedback, diff = "", ""
    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        run = await ctx.run(run_agent, issue, feedback, diff)
        if not run["diff"].strip():
            attempts.append({"attempt": attempt, "result": "no_changes", **_costs(run)})
            break
        diff = run["diff"]
        check = await ctx.run(verify, issue, diff)
        attempts.append(
            {
                "attempt": attempt,
                "result": "passed" if check["ok"] else "failed",
                **_costs(run, check),
            }
        )
        if check["ok"]:
            pr = await ctx.run(open_pr, issue, diff, run["summary"])
            return _finish(spec, "pr_opened", attempts, pr_url=pr["url"])
        feedback = check["output_tail"]
    status = "no_changes" if attempts and attempts[-1]["result"] == "no_changes" else "failed"
    return _finish(spec, status, attempts, last_failure=feedback[-2000:])


@app.task(timeout_seconds=12 * 3_600, retry=Retry(max_retries=0, wait_duration_ms=1_000))
async def factory_many(ctx: TaskContext, issues: list[dict], concurrency: int = 4) -> list[dict]:
    """Run factory for many issues in parallel, at most `concurrency` at a time.

    Each factory run gets its own Workflows instance, and each agent its own
    sandbox, so one failed issue doesn't affect the others.
    """
    for issue in issues:
        parse_issue(issue)  # fail fast on a bad batch, before spending anything
    await ctx.run(prepare_environment)
    gate = asyncio.Semaphore(max(1, concurrency))

    async def one(issue: dict) -> dict:
        async with gate:
            try:
                return await ctx.run(factory, issue, False)
            except Exception as exc:
                return {"title": issue.get("title"), "status": "error", "error": str(exc)[-2000:]}

    return await asyncio.gather(*(one(issue) for issue in issues))


# --- helpers -------------------------------------------------------------------


def _llm_env() -> dict[str, str]:
    """Sandbox environment. The real LLM key is included only on the fallback path."""
    env = {
        "LLM_MODEL": config.LLM_MODEL,
        "OPENHANDS_SUPPRESS_BANNER": "1",
        # LiteLLM fetches its price list from raw.githubusercontent.com on
        # import. The egress allow-list blocks that host, so use the bundled copy.
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }
    if config.LLM_BASE_URL:
        env["LLM_BASE_URL"] = config.LLM_BASE_URL
    if config.key_in_sandbox():
        env["LLM_API_KEY"] = config.llm_api_key()
        env["LLM_AUTH_MODE"] = "env"
    else:
        env["LLM_AUTH_MODE"] = "brokered"
    return env


def verify_command(spec: Issue) -> str:
    """Shell for the verify sandbox: clean checkout of base, apply diff, run checks."""
    repo = f"{W}/repo"
    clone = (
        f"test -d {repo}/.git"
        if spec.private
        else f"git clone --quiet --depth 1 --branch {shlex.quote(spec.base)} "
        f"{shlex.quote(spec.clone_url)} {repo}"
    )
    limit = config.VERIFY_SANDBOX_TIMEOUT_SECONDS - 120
    return (
        f"set -e; {clone}; cd {repo}; git apply --whitespace=nowarn {W}/change.patch; "
        f"cd {shlex.quote(spec.workdir)}; timeout -k 10 {limit} bash -lc {shlex.quote(spec.verify)}"
    )


def pr_body(spec: Issue, summary: dict) -> str:
    files = "\n".join(f"- `{f}`" for f in summary.get("files_changed", [])) or "- (none listed)"
    final = (summary.get("final_message") or "").strip() or "(no final message)"
    return (
        f"Opened by [OpenHands](https://github.com/OpenHands/software-agent-sdk) running in a "
        f"[Render Sandbox](https://render.com/docs/sandboxes), orchestrated by "
        f"[Render Workflows](https://render.com/docs/workflows).\n\n"
        f"## Task\n\n{spec.task.strip()}\n\n"
        f"## Agent summary\n\n{final}\n\n"
        f"## Files changed\n\n{files}\n\n"
        f"Verification: `{spec.verify or 'none'}` passed in a fresh sandbox.\n"
        f"LLM cost for the final attempt: ${summary.get('llm_cost_usd', 0):.2f}.\n"
    )


def _no_cost() -> dict:
    return {"llm_usd": 0.0, "sandbox_usd_max": 0.0, "sandbox_seconds": 0.0}


def _costs(*results: dict) -> dict:
    llm = sum(r.get("cost", {}).get("llm_usd", 0.0) for r in results)
    sandbox = sum(r.get("cost", {}).get("sandbox_usd_max", 0.0) for r in results)
    return {"llm_usd": round(llm, 6), "sandbox_usd_max": round(sandbox, 6)}


def log_cost(step: str, spec: Issue, cost: dict, **extra: object) -> None:
    """One JSON line per step, easy to grep or ship from the task logs."""
    log.info(json.dumps({"event": "cost", "step": step, "issue": spec.id, **cost, **extra}))


def _finish(spec: Issue, status: str, attempts: list[dict], **extra: object) -> dict:
    total = {
        "llm_usd": round(sum(a["llm_usd"] for a in attempts), 6),
        "sandbox_usd_max": round(sum(a["sandbox_usd_max"] for a in attempts), 6),
    }
    result = {
        "issue": spec.id,
        "status": status,
        "attempts": attempts,
        "total_cost": total,
        **extra,
    }
    log.info(json.dumps({"event": "factory_done", **result}))
    return result
