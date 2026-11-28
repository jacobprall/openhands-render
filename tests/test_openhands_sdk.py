"""Checks the OpenHands calls in sandbox/runner.py against the installed SDK.

Skipped unless openhands-sdk is installed (it needs Python 3.12+ and is heavy,
so it's not in requirements-dev.txt). Run it with:
    pip install -r sandbox/requirements.txt && pytest tests/test_openhands_sdk.py
No LLM call is made.
"""

import pytest

pytest.importorskip("openhands.sdk")
pytest.importorskip("openhands.tools")


def test_runner_sdk_calls_construct(tmp_path):
    from openhands.sdk import LLM, Conversation
    from openhands.sdk.conversation.response_utils import get_agent_final_response
    from openhands.tools.preset.default import get_default_agent
    from pydantic import SecretStr

    llm = LLM(model="anthropic/claude-sonnet-5", api_key=SecretStr("sk-fake"), usage_id="agent")
    agent = get_default_agent(llm=llm, cli_mode=True)
    assert {t.name for t in agent.tools} == {"terminal", "file_editor", "task_tracker"}
    conversation = Conversation(
        agent=agent, workspace=str(tmp_path), max_iteration_per_run=5, max_budget_per_run=1.0
    )
    try:
        metrics = conversation.conversation_stats.get_combined_metrics()
        assert metrics.accumulated_cost == 0
        assert conversation.state.execution_status.value == "idle"
        assert get_agent_final_response(conversation.state.events) == ""
    finally:
        conversation.close()


def test_runner_end_to_end_with_a_scripted_llm(tmp_path):
    """sandbox/runner.py with the real SDK and tools; the LLM is a local fake."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    from .fake_llm import serve

    origin = tmp_path / "origin"
    origin.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"],
    ):
        subprocess.run(["git", *args], cwd=origin, check=True)
    work = tmp_path / "work"
    work.mkdir()
    job = {
        "title": "Add a file",
        "task": "Create hello.txt containing hi.",
        "base": "main",
        "clone_url": f"file://{origin}",
        "max_iterations": 5,
    }
    (work / "job.json").write_text(json.dumps(job))
    server, requests = serve(
        [
            (
                "terminal",
                {"command": "echo hi > hello.txt", "summary": "write", "security_risk": "LOW"},
            ),
            ("finish", {"message": "Created hello.txt.", "summary": "done"}),
        ]
    )
    env = {
        **os.environ,
        "RUNNER_WORK_DIR": str(work),
        "LLM_MODEL": "openai/fake-model",
        "LLM_API_KEY": "sk-fake",
        "LLM_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
        "OPENHANDS_SUPPRESS_BANNER": "1",
    }
    runner = Path(__file__).resolve().parent.parent / "sandbox" / "runner.py"
    try:
        result = subprocess.run(
            [sys.executable, str(runner), str(work / "job.json")],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        server.shutdown()
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    summary = json.loads((work / "out" / "summary.json").read_text())
    assert summary["status"] == "finished"
    assert summary["final_message"] == "Created hello.txt."
    assert summary["files_changed"] == ["hello.txt"]
    assert summary["prompt_tokens"] == 200
    assert "+hi" in (work / "out" / "diff.patch").read_text()
    assert len(requests) == 2
    assert "Create hello.txt containing hi." in json.dumps(requests[0]["messages"])
