# How it's built

A walk through the code, in the order a run uses it. For setup and configuration, see the [README](../README.md).

- [Build the sandbox environment and snapshot it](#build-the-sandbox-environment-and-snapshot-it)
- [Run OpenHands headless in one sandbox](#run-openhands-headless-in-one-sandbox)
- [Lock down egress](#lock-down-egress)
- [Broker the LLM key](#broker-the-llm-key)
- [Wrap it in Workflows](#wrap-it-in-workflows)
- [Add the verify loop](#add-the-verify-loop)
- [Open the PR from Workflows](#open-the-pr-from-workflows)
- [Fan out](#fan-out)
- [Residual risks](#residual-risks)
- [Verified against live services](#verified-against-live-services)
- [What's next](#whats-next)

## Build the sandbox environment and snapshot it

The default sandbox image is Debian 12, whose Python is 3.11. The OpenHands SDK needs 3.12+, so [`sandbox/setup.sh`](../sandbox/setup.sh) installs git and tmux, uses `uv` to install Python 3.12, and installs the pinned `openhands-sdk` and `openhands-tools` into `/opt/openhands`.

[`ensure_snapshot`](../workflows/sandbox.py) runs that script once in a build sandbox and captures a **filesystem** snapshot, which can start sandboxes on any plan:

```python
await client.sandboxes.snapshots.create(
    box.id, kind="filesystem", name=name, ttl_seconds=0, wait=SandboxWaitOptions(timeout_seconds=900)
)
```

The snapshot name is a hash of `setup.sh` and `sandbox/requirements.txt`. Bump a version and the next run builds a new snapshot. Every later sandbox starts with `create(snapshot_name=...)`.

**Or bring an image.** [`sandbox/Dockerfile`](../sandbox/Dockerfile) builds the same environment. Import it into your sandbox group with `render sandbox-groups images import`, then set `SANDBOX_IMAGE` to its name. Sandboxes then start from the image and no snapshot is built.

## Run OpenHands headless in one sandbox

[`sandbox/runner.py`](../sandbox/runner.py) is the whole OpenHands integration:

```python
llm = LLM(model=os.environ["LLM_MODEL"], api_key=SecretStr(resolved_llm_key()),
          base_url=os.environ.get("LLM_BASE_URL") or None, usage_id="agent")
agent = get_default_agent(llm=llm, cli_mode=True)   # terminal, file editor, task tracker
conversation = Conversation(agent=agent, workspace="/workspace/repo",
                            max_iteration_per_run=100, max_budget_per_run=3.0)
conversation.send_message(build_prompt(job))
conversation.run()
```

The runner clones the repo (unless the host copied in a private checkout), applies the previous attempt's diff if there is one, runs the conversation, then writes `out/diff.patch` (everything the agent changed, against the base commit) and `out/summary.json` (status, final message, cost, tokens).

`run_agent` streams the sandbox's output with `exec`, so OpenHands' console view of each step shows up live in the task logs.

## Lock down egress

```python
NetworkPolicy(type="allow-list", rules=[EgressRule(domain=h) for h in config.agent_egress()])
```

[`workflows/config.py`](../workflows/config.py) builds the lists:

| Sandbox | Allowed hosts |
| --- | --- |
| Agent | `github.com`, `codeload.github.com`, the LLM host, `pypi.org`, `files.pythonhosted.org`, `registry.npmjs.org`, plus `EXTRA_EGRESS_HOSTS` |
| Verify | The same, without the LLM host |
| Snapshot build | `allow-all`: it runs only `setup.sh`, with no agent and no secrets |

The LLM host comes from the provider prefix of `LLM_MODEL` (`anthropic/...` becomes `api.anthropic.com`), or from `LLM_BASE_URL` when you use a gateway. Matching is exact, so `api.anthropic.com` doesn't cover other subdomains, and a wildcard is allowed only as the leftmost label. If a package install fails in the agent's logs with a connection error, the host is missing: add it to `EXTRA_EGRESS_HOSTS`.

## Broker the LLM key

[`ensure_llm_credential`](../workflows/credentials.py) creates (or updates) a credential named `openhands-llm` on the sandbox group with `client.sandboxes.credentials`. When a sandbox in that group makes an HTTPS request to the LLM host, Render sets the auth header from the stored secret. The API never returns the value.

The header depends on the provider: `x-api-key` for Anthropic, `x-goog-api-key` for Gemini, and `Authorization: Bearer` for OpenAI-compatible providers and any `LLM_BASE_URL` gateway. LiteLLM won't send a request with no key, so the runner passes the non-secret placeholder `brokered`, and Render overwrites the header on the way out.

`prepare_environment` rewrites the secret value on every factory run, so a rotated `LLM_API_KEY` takes effect. `run_agent` only checks that the credential exists and matches, because passing a value always creates a new version.

## Wrap it in Workflows

```python
app = Workflows(
    default_retry=Retry(max_retries=2, wait_duration_ms=5_000, backoff_scaling=2.0),
    default_timeout=1_800,
)

@app.task(timeout_seconds=4_200, retry=Retry(max_retries=1, wait_duration_ms=10_000))
async def run_agent(ctx: TaskContext, issue: dict, feedback: str = "", prior_diff: str = "") -> dict:
    ...
```

Each task in [`workflows/tasks.py`](../workflows/tasks.py) runs on its own instance with its own timeout and retry policy. Task arguments and results travel as JSON, capped at 4 MB per run, so issues are plain dicts and diffs over `MAX_DIFF_BYTES` (1 MB) are rejected.

`run_agent` retries once, for infrastructure failures only, because agent runs cost tokens. `factory` and `factory_many` have Workflows retries off: they decide on their own when to try again.

## Add the verify loop

`verify` judges the agent's work in a sandbox the agent never touched. It clones the base branch, applies the diff, and runs the issue's `verify` command from `workdir`.

On failure, `factory` runs the agent again with two inputs: the previous diff, applied before the agent starts, and the last 4,000 characters of the test output, appended to its prompt. The new diff is always against the base commit, so the one that passes is the whole change.

## Open the PR from Workflows

`open_pr` is the only code that reads `GITHUB_TOKEN`, and it runs on the workflow host. [`workflows/github.py`](../workflows/github.py) applies the diff to a fresh clone with `git apply --index`, commits with hooks skipped, and force-pushes `openhands/<issue-id>`. If a pull request for that branch is already open, it updates the body instead of opening a duplicate, so reruns are safe.

The token reaches git through `GIT_CONFIG_*` environment variables that set an `http.extraheader`, so it never appears in a command line, a remote URL, or a `.git/config`.

## Fan out

```python
gate = asyncio.Semaphore(concurrency)

async def one(issue):
    async with gate:
        return await ctx.run(factory, issue, False)

return await asyncio.gather(*(one(i) for i in issues))
```

`factory_many` validates every issue first, builds the environment once, then runs one `factory` per issue. Each gets its own Workflows instance and each agent its own sandbox. A failed issue comes back as `{"status": "error"}` without stopping the batch.

Keep `concurrency` under your LLM provider's rate limits. The sandbox group's own limit is 1,000 concurrent sandboxes on Pro (100 on Hobby), and the create API allows 100 sandboxes a minute.

## Residual risks

- **Credentials apply to the whole sandbox group.** Any sandbox in that group that can reach the LLM host gets the key injected into matching requests. Verify sandboxes can't reach it. If the workspace runs other sandbox workloads, set `SANDBOX_GROUP_ID` to a group you use only for this project.
- **The agent can still spend the key and send repo contents to the LLM provider.** It can't read the key, so it can't paste it to another host, but a prompt-injected agent can still call the provider and include repository files in the prompt.
- **Exfiltration through an allowed host.** A prompt-injected agent could send file contents to any allowed host that accepts unauthenticated writes. Keep the allow-list short.
- **Prompt injection from the repo.** The agent reads issues, code, and dependency output. Treat its diff as untrusted until a human reviews the pull request.
- **The agent can edit tests.** It can't change the verify command or see the verify sandbox, but it can change the tests that command runs. Review test changes in the pull request.
- **Snapshot builds use open egress.** `setup.sh` needs Debian mirrors, the Python download, and PyPI. It runs only this repo's script, with no agent and no secrets.
- **Fallback mode exposes the key.** With `LLM_KEY_IN_SANDBOX=true`, the agent can read `LLM_API_KEY` from its environment.

## Verified against live services

Tested end to end in November 2026 ([#2](https://github.com/render-examples/openhands-render/issues/2)), against real sandboxes and a deployed workflow service:

- `setup.sh` on the default image, the snapshot, and sandboxes starting from it in about 1.5 s.
- **Credential brokering.** `prepare_environment` created the `openhands-llm` credential (`x-api-key` for `api.anthropic.com`). From inside a sandbox, a request carrying the placeholder, a wrong key, or no key header all got `200`, so Render sets the header itself and overwrites what LiteLLM sent. The sandbox env had no `LLM_API_KEY`, and the key was in no log, diff, summary, or pull request.
- With `LLM_KEY_IN_SANDBOX=true`, the key is in the agent sandbox env only, not in files, logs, diffs, or pull requests.
- The egress allow-list: GitHub, PyPI, npm, and the LLM host get through; other hosts and plain HTTP fail.
- One `exec` stream held open for 7 minutes, including 3 minutes of silence and a 150 KB burst, with no lost output.
- A deployed workflow service (created with `render workflows create`, using the same settings as `render.yaml`): all six tasks register, `git` works on the Python runtime, and `scripts/trigger.py` ran `factory` through to a pull request.
- `factory` and `factory_many` opening pull requests, the verify-feedback retry, `open_pr` updating an existing pull request on a rerun, and every sandbox terminated afterward.
- The Workflows-level retry: a task that raised ran three times, with backoff, before it was marked failed.

Not exercised: applying `render.yaml` as a Blueprint from the Dashboard. The Blueprint passes `render blueprints validate`.

## What's next

### A native `RenderSandboxWorkspace`

OpenHands plugs into execution environments through its **Workspace** abstraction. Every remote workspace upstream (Docker, Kubernetes, OpenHands Cloud) starts the OpenHands agent server and talks to it over HTTP. A `RenderSandboxWorkspace(RemoteWorkspace)` would:

- on enter, create a sandbox from the agent server image or a snapshot, start `openhands-agent-server --host 0.0.0.0 --port 8000` with `exec`, and expose port 8000 on a public URL
- on exit, terminate the sandbox, or snapshot it and map `pause()` and `resume()` to sandbox suspend and resume

That would move the agent loop out of the sandbox entirely; today the loop runs there and only the key is kept out. It needs sandbox public URLs, which haven't shipped yet.

### Agent Canvas backend on a Render web service

OpenHands' Agent Canvas can use a remote backend: the `ghcr.io/openhands/agent-server` image with a session API key. That runs as a Render web service with a persistent disk at `~/.openhands` and the `OH_SESSION_API_KEYS_0` and `OH_SECRET_KEY` env vars. Agent code runs in the service container there, with no sandbox isolation, so it suits a single trusted user.
