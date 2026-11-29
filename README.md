# OpenHands on Render

Give this a GitHub issue and it opens a pull request. An [OpenHands](https://github.com/OpenHands/software-agent-sdk) coding agent writes the fix inside an isolated [Render Sandbox](https://render.com/docs/sandboxes), a second sandbox runs the tests, and [Render Workflows](https://render.com/docs/workflows) ties the steps together with retries, timeouts and fan-out.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/jacobprall/openhands-render)

```
factory_many                 one run per batch, at most N issues at a time
└── factory  #word-count     one issue, up to 3 attempts
    ├── run_agent            OpenHands in sandbox A → diff + summary
    ├── verify               tests in fresh sandbox B → pass, or failure output
    ├── run_agent            retry: prior diff + failure output
    ├── verify
    └── open_pr              push branch, open PR (workflow host only)
```

> Render Sandboxes and Render Workflows are both in public beta. APIs, defaults, limits and prices can change.

## Why it matters

A coding agent runs code it wrote itself: shell commands, package installs, test suites. That code is untrusted, so it can't run next to your Render API key or your GitHub token.

This guide shows the split that keeps it contained. Workflows tasks hold the credentials and make the decisions. Sandboxes do the work: each agent run gets a disposable microVM that can reach GitHub, its LLM provider and package registries, and nothing else. The agent never gets a GitHub token. It hands back a diff, and the workflow decides whether that diff becomes a pull request.

It's small on purpose: about 1,100 lines of commented Python across a handful of files, no OpenHands fork, and no framework beyond the Render and OpenHands SDKs.

### What it demonstrates on Render

- **Sandboxes as the agent's machine:** the whole OpenHands agent loop runs headless inside a sandbox, with its terminal, file editor and task tracker tools.
- **Snapshots:** the OpenHands environment is built once and snapshotted, so each run starts warm instead of reinstalling the SDK.
- **Egress allow-lists:** agent sandboxes reach only GitHub, the LLM provider and package registries. Verify sandboxes don't even get the LLM provider.
- **Workflows:** each step is a task with its own instance, timeout and retry policy. Tasks chain with `ctx.run` and fan out with `asyncio.gather`.
- **Blueprints:** one `render.yaml` with `type: workflow` deploys the service and prompts for each secret.

## How a run flows

1. `factory` runs `prepare_environment`. The first time, it creates a sandbox, runs [`sandbox/setup.sh`](sandbox/setup.sh) to install the OpenHands SDK, and saves a filesystem snapshot named after a hash of that script and the pinned versions. Later runs find the snapshot and skip this. It also creates (or updates) a sandbox-group credential that injects `LLM_API_KEY` into HTTPS requests to the LLM host.
2. `run_agent` creates a sandbox from the snapshot with an egress allow-list. The LLM key is not in the sandbox environment. It copies in [`sandbox/runner.py`](sandbox/runner.py) and a `job.json`, then runs the runner and streams its output into the task logs.
3. Inside the sandbox, the runner clones the repo, builds an OpenHands `LLM`, calls `get_default_agent(llm, cli_mode=True)`, starts a `Conversation` on the checkout, sends the task, and calls `run()`. When the agent finishes, the runner writes `git diff` against the base commit and a summary JSON with the status, final message, cost and tokens.
4. `run_agent` copies both files out with `copy_from` and terminates the sandbox.
5. `verify` creates a fresh sandbox with no secrets, clones the base branch, applies the diff, and runs the issue's `verify` command.
6. If verification fails, `factory` runs the agent again, starting from the previous diff and with the failure output in its prompt, up to `MAX_ATTEMPTS`.
7. When verification passes, `open_pr` runs on the workflow host. It applies the diff to a fresh clone, commits, force-pushes `openhands/<issue-id>`, and opens a pull request, or updates the one already open.

## Security

| Secret | Workflow host | Agent sandbox | Verify sandbox |
| --- | --- | --- | --- |
| `RENDER_API_KEY`, `RENDER_WORKSPACE_ID` | Creates and drives sandboxes | Never | Never |
| `GITHUB_TOKEN` | Pushes branches, opens PRs (`open_pr` only) | Never | Never |
| `LLM_API_KEY` | Held here, brokered onto requests to the LLM host | Never, by default. Yes if `LLM_KEY_IN_SANDBOX=true`. | Never |

- **The LLM key stays on the host by default.** `prepare_environment` creates a credential on the sandbox group (`sandboxes.credentials` in the Render SDK 1.11). When a sandbox makes an HTTPS request to the LLM host, Render injects the key into the request, and the API never returns the secret value. The sandbox env does not contain `LLM_API_KEY`. Use a key dedicated to this workload, with a spend limit at the provider. `MAX_BUDGET_USD` also caps each attempt through OpenHands' `max_budget_per_run`. Creating or changing the credential needs a workspace admin, and your Render API key needs permission to manage sandbox credentials.
- **Fallback: `LLM_KEY_IN_SANDBOX=true`.** Use this only if brokering can't cover your provider (an unknown model string and no `LLM_BASE_URL`) or the credentials API isn't available in the workspace. The error message tells you to set the flag; the tasks will not fall back on their own. In this mode the agent can read the key, as in the original Phase 1 design.
- **The agent can't push.** It has no GitHub credentials, so it can clone public repos and nothing more. For a private repo, set `"private": true` on the issue: the host clones it with its token and copies in a checkout that holds no credentials.
- **Egress is an allow-list.** Agent sandboxes reach `github.com`, `codeload.github.com`, the LLM provider's API host, `pypi.org`, `files.pythonhosted.org` and `registry.npmjs.org`. Add more with `EXTRA_EGRESS_HOSTS`. The LLM host comes from `LLM_MODEL`, or from `LLM_BASE_URL` when you use a gateway.
- **Verification is out of the agent's reach.** Tests run in a separate sandbox from a clean checkout plus the diff. The agent can't edit the verify command or see that sandbox. It can still change the tests themselves, so review test changes in the PR.
- **The host never runs repository code.** `open_pr` uses `git apply`, which only writes files and refuses paths outside the repo. Commit hooks are skipped. The token reaches git through an environment-scoped header, never a URL or `.git/config`.
- **CI changes are refused by default.** Once merged, and for some triggers as soon as the PR opens, changes under `.github/workflows/` can run with your repository's secrets. `open_pr` refuses diffs that touch them unless `ALLOW_WORKFLOW_CHANGES=true`. A fine-grained token without the Workflows permission enforces the same thing on GitHub's side.
- **Sandboxes always end.** Each sandbox is terminated when its task finishes, and has a hard `timeout_seconds` in case the task crashes first.

### Residual risks

- **Credential brokering has not been verified against a live workspace.** Public Render docs still say brokering is not generally available, even though the `render` 1.11 SDK exposes `sandboxes.credentials`. Whether injection overwrites a header LiteLLM already set (it sends a non-secret placeholder, because it will not issue a request with `api_key=None`) is unverified. If a run fails with an auth error from the provider, set `LLM_KEY_IN_SANDBOX=true` and tell us what you saw.
- **Credentials apply to the whole sandbox group.** Any sandbox in that group that can reach the LLM host gets the key injected into matching requests. Verify sandboxes can't reach it (egress). If the workspace runs other sandbox workloads, set `SANDBOX_GROUP_ID` to a group you use only for this project.
- **The agent can still spend the key and send repo contents to the LLM provider.** It can't read the key, so it can't paste it to another allowed host, but a prompt-injected agent can still call the provider and include repository files in the prompt.
- **Exfiltration of repository contents through an allowed host.** A prompt-injected agent could send file contents to any host on the allow-list that accepts writes without auth. The list is short for that reason. Keep it short.
- **Prompt injection from the repo.** The agent reads issues, code and dependency output. Treat its diff as untrusted until a human reviews the PR.
- **Snapshot builds use open egress.** `setup.sh` needs Debian mirrors, the Python download and PyPI, so the build sandbox has `allow-all`. It runs only this repo's script, with no agent and no secrets.

## Get running

You need:

- A Render workspace with [Sandboxes](https://render.com/docs/sandboxes) enabled, a Render API key and your workspace ID (`tea-...`)
- An LLM provider key. The default model is `anthropic/claude-sonnet-5`. Any [LiteLLM model string](https://docs.litellm.ai/docs/providers) works. A workspace admin has to create the credential the first time: with a non-admin API key, `prepare_environment` fails with `403 forbidden`. Ask an admin to run `python scripts/run_local.py --build-snapshot` once, or set `LLM_KEY_IN_SANDBOX=true` to skip brokering.
- In a shared workspace, a sandbox group used only for this project (`SANDBOX_GROUP_ID`), because the LLM credential applies to every sandbox in its group
- A GitHub token with **Contents** and **Pull requests** write access to the target repo
- Python 3.11+ for the scripts, and the [Render CLI](https://render.com/docs/cli) 2.34+ for local workflow runs

### 1. Run one issue from your machine

Local runs skip Workflows: the tasks run in your process, while the agent and the tests still run in real sandboxes.

```bash
git clone https://github.com/jacobprall/openhands-render && cd openhands-render
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in the secrets and TARGET_REPO

python scripts/run_local.py --build-snapshot     # once, a few minutes
python scripts/run_local.py examples/issues/01-word-count-hyphens.json --agent-only
```

The example issues target [`examples/demo-app`](examples/demo-app), a tiny package with a real bug, inside this repo. They leave `repo` blank on purpose. Set `TARGET_REPO=your-org/your-repo` in `.env` (or add a `repo` field to the issue JSON) so pull requests land on a repo you own. There is no built-in default; the scripts error if both are missing.

`--agent-only` stops after `run_agent` and prints the diff, the summary and the cost. You'll see the agent's tool calls stream past as it works. Drop the flag to run the whole factory: verify, retry, pull request.

### 2. Deploy the workflow

Click **Deploy to Render**, or create a Blueprint from your fork. Render reads [`render.yaml`](render.yaml):

```yaml
services:
  - type: workflow
    name: openhands-render
    runtime: python
    region: oregon
    buildCommand: pip install -r requirements.txt
    startCommand: python -m workflows.main
```

It prompts for `RENDER_API_KEY`, `RENDER_WORKSPACE_ID`, `GITHUB_TOKEN` and `LLM_API_KEY`. On start, `workflows/main.py` calls `app.start()`, which registers the six tasks under the slug `openhands-render`.

### 3. Trigger a run by API

```bash
python scripts/trigger.py examples/issues/01-word-count-hyphens.json --wait
python scripts/trigger.py examples/issues/*.json --concurrency 3      # factory_many
```

[`scripts/trigger.py`](scripts/trigger.py) calls `RenderAsync().workflows.start_task("openhands-render/factory", [issue])`. Follow the run, its subtasks and their streamed sandbox logs in the Dashboard under your workflow's **Runs**. From any other app, start the same task with the [Render API](https://render.com/docs/workflows-running).

To develop the tasks locally against the Workflows runtime instead:

```bash
render workflows dev -- python -m workflows.main
RENDER_USE_LOCAL_DEV=true python scripts/trigger.py examples/issues/01-word-count-hyphens.json
```

## The guide, step by step

### Build the sandbox environment and snapshot it

The default sandbox image is Debian 12, whose Python is 3.11. The OpenHands SDK needs 3.12+, so [`setup.sh`](sandbox/setup.sh) installs git and tmux, uses `uv` to install Python 3.12, and installs the pinned `openhands-sdk` and `openhands-tools` into `/opt/openhands`.

[`ensure_snapshot`](workflows/sandbox.py) runs that script once and captures a **filesystem** snapshot, which can start sandboxes on any plan:

```python
await client.sandboxes.snapshots.create(
    box.id, kind="filesystem", name=snapshot_name(), ttl_seconds=0, wait=True
)
```

The name is a hash of `setup.sh` and `sandbox/requirements.txt`. Bump a version and the next run builds a new snapshot. Every later sandbox starts with `create(snapshot_name=...)`.

**Or bring an image.** [`sandbox/Dockerfile`](sandbox/Dockerfile) builds the same environment. Import it into your sandbox group with `render sandbox-groups images import`, then set `SANDBOX_IMAGE` to its name. Sandboxes then start from the image and no snapshot is built.

### Run OpenHands headless in one sandbox

[`sandbox/runner.py`](sandbox/runner.py) is the whole OpenHands integration:

```python
# LLM_API_KEY is unset when the host brokers the key. LiteLLM will not send a
# request with api_key=None, so the runner passes a non-secret placeholder.
llm = LLM(model=os.environ["LLM_MODEL"], api_key=SecretStr(os.environ.get("LLM_API_KEY") or "brokered"),
          base_url=os.environ.get("LLM_BASE_URL") or None, usage_id="agent")
agent = get_default_agent(llm=llm, cli_mode=True)   # terminal, file editor, task tracker
conversation = Conversation(agent=agent, workspace="/workspace/repo",
                            max_iteration_per_run=100, max_budget_per_run=3.0)
conversation.send_message(build_prompt(job))
conversation.run()
```

`run_agent` streams the sandbox's output with `exec`, so OpenHands' console view of each step shows up live in the task logs.

### Lock down egress

```python
NetworkPolicy(type="allow-list", rules=[EgressRule(domain=h) for h in config.agent_egress()])
```

[`workflows/config.py`](workflows/config.py) builds the list. Matching is exact, so `api.anthropic.com` doesn't cover other subdomains, and a wildcard is allowed only as the leftmost label. If a package install fails in the agent's logs with a connection error, the host is missing: add it to `EXTRA_EGRESS_HOSTS`.

### Wrap it in Workflows

```python
app = Workflows(default_retry=Retry(max_retries=2, wait_duration_ms=5_000), default_timeout=1_800)

@app.task(timeout_seconds=4_200, retry=Retry(max_retries=1, wait_duration_ms=10_000))
async def run_agent(ctx: TaskContext, issue: dict, feedback: str = "", prior_diff: str = "") -> dict:
    ...
```

Task arguments and results travel as JSON, capped at 4 MB per run, so issues are plain dicts and diffs over `MAX_DIFF_BYTES` (1 MB) are rejected. `run_agent` retries once, for infrastructure failures only. `factory` has retries off: it decides on its own when to try again.

### Add the verify loop

`verify` judges the agent's work in a sandbox the agent never touched. On failure, `factory` runs the agent again with two inputs: the previous diff, applied before the agent starts, and the last 4,000 characters of the test output, appended to its prompt. The new diff is always against the base commit, so the one that passes is the whole change.

### Open the PR from Workflows

`open_pr` is the only code that reads `GITHUB_TOKEN`. Branch names are deterministic (`openhands/<issue-id>`), the push is a force push to that branch, and an open PR for it is updated instead of duplicated, so retries are safe to repeat.

### Fan out

```python
gate = asyncio.Semaphore(concurrency)

async def one(issue):
    async with gate:
        return await ctx.run(factory, issue, False)

return await asyncio.gather(*(one(i) for i in issues))
```

Each `factory` run gets its own instance and each agent its own sandbox. A failed issue comes back as `{"status": "error"}` without stopping the batch. Keep `concurrency` under your provider's rate limits. The sandbox group's own limit is 1,000 concurrent sandboxes on Pro (100 on Hobby), and the create API allows 100 sandboxes a minute.

### Issue format

```json
{
  "repo": "your-org/your-repo",
  "base": "main",
  "workdir": "examples/demo-app",
  "id": "word-count-hyphens",
  "title": "word_count splits hyphenated words and contractions",
  "task": "Plain-language description of the change, as you'd write it for a teammate.",
  "verify": "python3.12 -m venv /tmp/venv && /tmp/venv/bin/pip install -q -e '.[test]' && /tmp/venv/bin/pytest -q",
  "private": false
}
```

`repo` is the GitHub `owner/name` (or a github.com URL) the pull request should land on. You can omit it when `TARGET_REPO` is set in the environment; the issue's `repo` field wins when both are present. The example issues omit it, so you have to choose a target. The run fails with a clear error if neither is set.

`verify` runs from `workdir` with a timeout. Leave it empty to skip verification and open the PR straight after the agent finishes.

## Configuration

| Variable | Default | What it does |
| --- | --- | --- |
| `RENDER_API_KEY` | (required) | Creates and drives sandboxes from the workflow host |
| `RENDER_WORKSPACE_ID` | (required) | The workspace sandboxes are created in |
| `GITHUB_TOKEN` | (required) | Used by `open_pr` only |
| `LLM_API_KEY` | (required) | Held on the host and brokered onto LLM requests; never enters a sandbox by default |
| `LLM_MODEL` | `anthropic/claude-sonnet-5` | Any LiteLLM model string; also picks the LLM egress host and auth header |
| `LLM_BASE_URL` | (none) | A gateway or proxy; becomes the only LLM host allowed, with `Authorization: Bearer` |
| `LLM_KEY_IN_SANDBOX` | `false` | Fallback: put `LLM_API_KEY` in the agent sandbox env |
| `TARGET_REPO` | (none) | Default `owner/name` when an issue has no `repo` field |
| `SANDBOX_PLAN` | `2c-4g` | `1c-2g`, `2c-4g`, `4c-8g` or `8c-16g` |
| `SANDBOX_IMAGE` | (none) | Use an imported image instead of the snapshot |
| `SANDBOX_GROUP_ID` | (default group) | Pin sandboxes and the LLM credential to this group |
| `MAX_ATTEMPTS` | `3` | Agent attempts per issue |
| `MAX_ITERATIONS` | `100` | OpenHands steps per attempt |
| `MAX_BUDGET_USD` | `3.0` | OpenHands LLM spend cap per attempt |
| `AGENT_SANDBOX_TIMEOUT_SECONDS` | `3600` | Hard lifetime of an agent sandbox |
| `VERIFY_SANDBOX_TIMEOUT_SECONDS` | `1200` | Hard lifetime of a verify sandbox |
| `EXTRA_EGRESS_HOSTS` | (none) | Comma-separated hosts to add to the allow-lists |
| `ALLOW_WORKFLOW_CHANGES` | `false` | Let `open_pr` push changes under `.github/workflows/` |

## Cost and limits

Each step logs one JSON line, and `factory` returns the totals:

```json
{"event": "cost", "step": "run_agent", "issue": "word-count-hyphens", "llm_usd": 0.061788, "sandbox_usd_max": 0.002558, "sandbox_seconds": 29.1, "status": "finished"}
```

Measured on a live workspace (November 2026, `anthropic/claude-sonnet-5`, `2c-4g` sandboxes, Oregon):

| Run | Wall time | LLM | Sandboxes (upper bound) |
| --- | --- | --- | --- |
| Build the snapshot (once) | 26 s | $0 | < $0.01 |
| `factory`, one example issue (agent 29 s, verify 6 s, PR) | 43 s | $0.06 | $0.003 |
| `factory_many`, three examples plus one more, concurrency 4 | 89 s | $0.22 total | $0.015 total |
| `factory` where verify fails once and the retry passes | 100 s | $0.06 | $0.007 |

A sandbox starts from the snapshot in about 1.5 s. The example issues are small on purpose; a real issue on a real codebase takes more turns and costs more.

- **LLM:** usually most of the bill. `llm_usd` is OpenHands' own accounting from LiteLLM's price table. `MAX_BUDGET_USD` and `MAX_ITERATIONS` cap each attempt and `MAX_ATTEMPTS` caps the retries, so the worst case per issue is about `MAX_ATTEMPTS × MAX_BUDGET_USD`.
- **Sandboxes:** at the [published beta prices](https://render.com/docs/sandboxes-limits), CPU is $0.12 per CPU-hour of actual use and memory $0.019 per GB-hour provisioned. A `2c-4g` sandbox costs at most about $0.32 an hour. `sandbox_usd_max` assumes full CPU use, so it's an upper bound. Sandbox billing is new, so check your invoice against it.
- **Workflows:** billed per task run, by compute plan and duration. The tasks here mostly wait on sandboxes, so the default `flex` plan is enough.
- **Limits that matter here:** sandboxes run in **Oregon only**. A sandbox lives at most 30 days, but a Workflows task at most 24 hours. Each sandbox has 40 GB of disk. Snapshot captures are rate-limited to 10 a minute, which is one reason the snapshot is built once and not per run.

## Repository layout

| File | What it does |
| --- | --- |
| [`render.yaml`](render.yaml) | The workflow service Blueprint |
| [`sandbox/setup.sh`](sandbox/setup.sh) | Installs Python 3.12 and the OpenHands SDK; the snapshot is built from it |
| [`sandbox/Dockerfile`](sandbox/Dockerfile) | The same environment as an image, if you'd rather import one |
| [`sandbox/runner.py`](sandbox/runner.py) | One headless OpenHands run, inside the sandbox |
| [`workflows/tasks.py`](workflows/tasks.py) | `run_agent`, `verify`, `open_pr`, `factory`, `factory_many` |
| [`workflows/sandbox.py`](workflows/sandbox.py) | Create, exec, copy and terminate helpers, and the snapshot cache |
| [`workflows/credentials.py`](workflows/credentials.py) | Create or update the sandbox-group credential that injects the LLM key |
| [`workflows/config.py`](workflows/config.py) | Settings, egress allow-lists and prices. Start here to tune it. |
| [`workflows/github.py`](workflows/github.py) | Branch push and pull request, on the host |
| [`scripts/run_local.py`](scripts/run_local.py) | One issue end to end without deploying |
| [`scripts/trigger.py`](scripts/trigger.py) | Start `factory` or `factory_many` through the Render API |
| [`examples/`](examples) | Sample issues and the demo package they target |

## Develop

```bash
pip install -r requirements-dev.txt
pytest          # no Render, GitHub or LLM credentials needed
ruff check . && ruff format --check .
```

The tests cover the issue format, egress lists, cost math, the factory's retry and fan-out logic, the GitHub push and PR calls, and the runner's clone-diff-summary path against local git repos. [`tests/test_openhands_sdk.py`](tests/test_openhands_sdk.py) also runs `runner.py` end to end with the real OpenHands SDK and a scripted local LLM. It needs Python 3.12+ and `pip install -r sandbox/requirements.txt`, and skips otherwise.

### Verified against live services

Tested end to end in November 2026 ([#2](https://github.com/jacobprall/openhands-render/issues/2)), against real sandboxes and a deployed workflow service:

- `setup.sh` on the default image, the snapshot, and sandboxes starting from it.
- **Credential brokering.** `prepare_environment` created the `openhands-llm` credential (`x-api-key` for `api.anthropic.com`). From inside a sandbox, a request carrying the placeholder, a wrong key or no key header all got `200`, so Render sets the header itself and overwrites whatever LiteLLM sent. A full agent run worked in this default mode. The sandbox env had no `LLM_API_KEY`, and the key was in no log, diff, summary or pull request.
- One `exec` stream held open for 7 minutes, including 3 minutes of silence and a 150 KB burst, with no lost output.
- The egress allow-list: GitHub, PyPI, npm and the LLM host get through; other hosts and plain HTTP fail.
- A deployed workflow service (created with `render workflows create`, using the same settings as `render.yaml`): all six tasks register, `git` works on the Python runtime, and `scripts/trigger.py` ran `factory` through to a pull request.
- `factory` and `factory_many` opening pull requests, the verify-feedback retry, `open_pr` updating an existing pull request on a rerun, and every sandbox terminated afterward.
- The Workflows-level retry: a task that raised was run again twice (three attempts, with backoff) before it was marked failed.
- With `LLM_KEY_IN_SANDBOX=true`, the key is in the agent sandbox env only, not in files, logs, diffs or pull requests.

Not exercised: applying `render.yaml` as a Blueprint from the Dashboard. The Blueprint passes `render blueprints validate`, but the Render API can't apply one.

## Next

### Phase 2: a native `RenderSandboxWorkspace`

OpenHands V1 plugs into execution environments through its **Workspace** abstraction. Every remote workspace upstream (Docker, Kubernetes `AgentSandbox`, OpenHands Cloud) starts the OpenHands agent server and talks to it over HTTP. A `RenderSandboxWorkspace(RemoteWorkspace)` would:

- on enter, create a sandbox from the agent server image or a snapshot, start `openhands-agent-server --host 0.0.0.0 --port 8000` with `exec`, set the idle timeout to 0, and expose port 8000 on a public URL
- on exit, terminate the sandbox or snapshot it to resume later, mapping `pause()` and `resume()` to sandbox suspend and resume

That would move the agent loop out of the sandbox entirely (today the loop still runs there; only the key is kept out, via credential brokering). It needs sandbox **Public URLs**, which haven't shipped yet. The plan is to upstream it as `openhands-workspace[render]` once they do.

### Agent Canvas backend on a Render web service

OpenHands' Agent Canvas can use a remote backend: the `ghcr.io/openhands/agent-server` image with a session API key. That runs as a plain Render **web service** with a persistent disk at `~/.openhands` and the `OH_SESSION_API_KEYS_0` and `OH_SECRET_KEY` env vars. It's the Render equivalent of OpenHands' Modal backend guide. Agent code runs in the service container there, with no sandbox isolation, so it suits a single trusted user. A Blueprint for it is a likely next addition.

## License

MIT. See [LICENSE](LICENSE).
