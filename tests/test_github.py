import base64
import json

import httpx
import pytest

from workflows import github

DIFF = """diff --git a/src/app.py b/src/app.py
index 1..2 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-a
+b
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
new file mode 100644
"""


def test_touched_paths():
    assert github.touched_paths(DIFF) == ["src/app.py", ".github/workflows/ci.yml"]


def test_ci_changes_are_refused_by_default():
    with pytest.raises(PermissionError, match="ci.yml"):
        github.check_diff_policy(DIFF)
    github.check_diff_policy(DIFF, allow_workflow_changes=True)
    github.check_diff_policy(DIFF.split("diff --git a/.github")[0])


def test_token_never_appears_in_plain_text_in_git_env():
    env = github.git_env("ghp_secret")
    assert "ghp_secret" not in json.dumps({k: v for k, v in env.items() if k.startswith("GIT_")})
    header = env["GIT_CONFIG_VALUE_0"].split()[-1]
    assert base64.b64decode(header).decode() == "x-access-token:ghp_secret"


def test_token_required(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        github.token()


async def test_opens_a_new_pull_request():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.url.params.get("head")))
        assert request.headers["Authorization"] == "Bearer t"
        if request.method == "GET":
            return httpx.Response(200, json=[])
        body = json.loads(request.content)
        assert body["head"] == "openhands/x" and body["base"] == "main"
        return httpx.Response(201, json={"html_url": "https://github.com/a/b/pull/1"})

    url = await github.open_or_update_pr(
        "a/b", "main", "openhands/x", "T", "B", "t", transport=httpx.MockTransport(handler)
    )
    assert url == "https://github.com/a/b/pull/1"
    assert calls == [
        ("GET", "/repos/a/b/pulls", "a:openhands/x"),
        ("POST", "/repos/a/b/pulls", None),
    ]


async def test_reuses_the_open_pull_request_on_retry():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[{"number": 7, "html_url": "https://x/pull/7"}])
        assert request.method == "PATCH" and request.url.path == "/repos/a/b/pulls/7"
        return httpx.Response(200, json={})

    url = await github.open_or_update_pr(
        "a/b", "main", "openhands/x", "T", "B", "t", transport=httpx.MockTransport(handler)
    )
    assert url == "https://x/pull/7"


def test_push_branch_applies_commits_and_force_pushes(tmp_path, monkeypatch):
    import subprocess

    def git(*args, cwd):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    seed = tmp_path / "seed"
    seed.mkdir()
    git("init", "-q", "-b", "main", cwd=seed)
    (seed / "app.py").write_text("a\n")
    git("add", ".", cwd=seed)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
    remote = tmp_path / "remote.git"
    git("clone", "-q", "--bare", str(seed), str(remote), cwd=tmp_path)

    # Stand in for github.com: clone the local bare repo instead.
    monkeypatch.setattr(
        github,
        "clone",
        lambda repo, base, dest, tok: git(
            "clone", "-q", "-b", base, str(remote), str(dest), cwd=tmp_path
        ),
    )
    diff = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b\n"
    for attempt in ("one", "two"):  # a retry force-pushes over the first branch
        work = tmp_path / attempt
        work.mkdir()
        github.push_branch("a/b", "main", "openhands/x", diff, f"msg {attempt}", work, "tok")

    log = git("log", "--format=%s %an", "openhands/x", cwd=remote).stdout.splitlines()
    assert log[0] == "msg two OpenHands on Render"
    assert len(log) == 2  # init + one agent commit, not two stacked
    assert git("show", "openhands/x:app.py", cwd=remote).stdout == "b\n"
