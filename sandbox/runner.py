"""Run OpenHands headless inside a Render Sandbox.

The workflow copies this file and a job.json into the sandbox, then runs it
with the sandbox's OpenHands virtualenv:

    /opt/openhands/bin/python /workspace/runner.py /workspace/job.json

It clones the repo (unless the host already copied one in), runs one
OpenHands conversation against it, and writes two files for the host to copy
back out:

    /workspace/out/diff.patch     every change the agent made, against the base commit
    /workspace/out/summary.json   status, final message, LLM cost and tokens, timings

LLM_MODEL and optionally LLM_BASE_URL come from the sandbox env. LLM_API_KEY
is present only when the host has opted into LLM_KEY_IN_SANDBOX; the default
path brokers the real key outside the sandbox. No GitHub token is ever present here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

WORK = Path(os.environ.get("RUNNER_WORK_DIR", "/workspace"))
REPO = WORK / "repo"
OUT = WORK / "out"

# Paths OpenHands or tooling may create that never belong in a pull request.
DIFF_EXCLUDES = [":(exclude).openhands", ":(exclude).openhands/**"]

# Used when the host brokers the real key and LLM_API_KEY is unset in the sandbox.
PLACEHOLDER_LLM_KEY = "brokered"


def resolved_llm_key() -> str:
    """The key passed to OpenHands. A placeholder is not a credential."""
    return os.environ.get("LLM_API_KEY") or PLACEHOLDER_LLM_KEY


def git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd or REPO, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def build_prompt(job: dict) -> str:
    """The message the agent gets: the task, where to work, how it will be checked."""
    parts = [f"# {job['title']}", "", job["task"].strip(), ""]
    workdir = job.get("workdir") or "."
    parts.append(f"The repository is checked out at {REPO}. Work in `{workdir}`.")
    if job.get("verify"):
        parts.append(
            "When you're done, these commands must pass (run them yourself first):\n"
            f"```bash\ncd {workdir} && {job['verify']}\n```"
        )
    parts.append(
        "Do not commit, push, or create branches. Leave your changes in the working "
        "tree; they are collected as a diff after you finish."
    )
    if job.get("feedback"):
        parts += [
            "",
            "## Previous attempt failed verification",
            "Your earlier changes are already applied. Verification output:",
            f"```text\n{job['feedback'].strip()}\n```",
            "Fix the cause, not the symptom.",
        ]
    return "\n".join(parts)


def prepare_repo(job: dict) -> str:
    """Clone the base branch (unless already present) and return the base commit."""
    if not (REPO / ".git").exists():
        git("clone", "--depth", "1", "--branch", job["base"], job["clone_url"], str(REPO), cwd=WORK)
    base_sha = git("rev-parse", "HEAD")
    prior = WORK / "prior.patch"
    if prior.exists() and prior.stat().st_size:
        git("apply", "--whitespace=nowarn", str(prior))
    return base_sha


def collect_diff(base_sha: str) -> Path:
    """Stage everything (new files included) and diff it against the base commit."""
    git("add", "-A")
    patch = git("diff", "--cached", "--binary", base_sha, "--", ".", *DIFF_EXCLUDES)
    path = OUT / "diff.patch"
    path.write_text(patch + "\n" if patch else "")
    return path


def run_agent(job: dict) -> dict:
    # Imported here so the helpers above stay importable without the SDK (tests).
    from openhands.sdk import LLM, Conversation
    from openhands.sdk.conversation.response_utils import get_agent_final_response
    from openhands.tools.preset.default import get_default_agent
    from pydantic import SecretStr

    # When the host brokers the key, LLM_API_KEY is unset here. LiteLLM
    # refuses to send a request with api_key=None, so we pass a non-secret
    # placeholder; Render is expected to set the real auth header on the way
    # out. Whether it overwrites a header LiteLLM already set has not been
    # verified against a live workspace.
    llm = LLM(
        model=os.environ["LLM_MODEL"],
        api_key=SecretStr(resolved_llm_key()),
        base_url=os.environ.get("LLM_BASE_URL") or None,
        usage_id="agent",
    )
    # cli_mode=True drops the browser tools: terminal, file editor, task tracker.
    agent = get_default_agent(llm=llm, cli_mode=True)
    conversation = Conversation(
        agent=agent,
        workspace=str(REPO),
        max_iteration_per_run=int(job.get("max_iterations", 100)),
        max_budget_per_run=job.get("max_budget_usd"),
    )
    try:
        conversation.send_message(build_prompt(job))
        conversation.run()
        metrics = conversation.conversation_stats.get_combined_metrics()
        usage = metrics.accumulated_token_usage
        return {
            "status": conversation.state.execution_status.value,
            "final_message": get_agent_final_response(conversation.state.events)[-4000:],
            "llm_cost_usd": round(metrics.accumulated_cost, 6),
            "prompt_tokens": usage.prompt_tokens if usage else 0,
            "completion_tokens": usage.completion_tokens if usage else 0,
            "cache_read_tokens": usage.cache_read_tokens if usage else 0,
        }
    finally:
        conversation.close()


def main(job_path: str) -> int:
    job = json.loads(Path(job_path).read_text())
    OUT.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    summary: dict = {"status": "error", "llm_cost_usd": 0.0}
    base_sha = None
    try:
        base_sha = prepare_repo(job)
        summary.update(run_agent(job))
    except Exception as exc:  # report, don't crash: the host still wants a summary
        summary["error"] = f"{type(exc).__name__}: {exc}"[-4000:]
    finally:
        if base_sha:
            patch = collect_diff(base_sha)
            summary["diff_bytes"] = patch.stat().st_size
            summary["files_changed"] = git(
                "diff", "--cached", "--name-only", base_sha, "--", ".", *DIFF_EXCLUDES
            ).splitlines()
        summary["base_sha"] = base_sha
        summary["agent_seconds"] = round(time.monotonic() - started, 1)
        (OUT / "summary.json").write_text(json.dumps(summary, indent=2))
        print(json.dumps({"event": "runner_done", **summary}), flush=True)
    return 0 if "error" not in summary else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else str(WORK / "job.json")))
