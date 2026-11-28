"""Settings, egress rules and price constants. Start here to tune the template."""

from __future__ import annotations

import os
from urllib.parse import urlparse

# --- Sandbox -----------------------------------------------------------------

# Compute plan for agent and verify sandboxes: 1c-2g, 2c-4g, 4c-8g or 8c-16g.
SANDBOX_PLAN = os.environ.get("SANDBOX_PLAN", "2c-4g")

# Hard cap on a sandbox's lifetime. Render terminates it after this, even if a
# task forgets to. Agent runs get the longer limit.
AGENT_SANDBOX_TIMEOUT_SECONDS = int(os.environ.get("AGENT_SANDBOX_TIMEOUT_SECONDS", "3600"))
VERIFY_SANDBOX_TIMEOUT_SECONDS = int(os.environ.get("VERIFY_SANDBOX_TIMEOUT_SECONDS", "1200"))

# Optional: an image imported with `render sandbox-groups images import`, built
# from sandbox/Dockerfile. When set, sandboxes start from it and no snapshot is
# built. Leave empty to use the default base image plus a snapshot.
SANDBOX_IMAGE = os.environ.get("SANDBOX_IMAGE", "")

# Pin sandboxes and the LLM credential to this group. Empty uses the workspace
# default. Credentials apply to every sandbox in the group, so a dedicated
# group is safer if the workspace runs other workloads too.
SANDBOX_GROUP_ID = os.environ.get("SANDBOX_GROUP_ID", "")

# Python interpreter in the sandbox environment (setup.sh and the Dockerfile
# both install the OpenHands SDK into this virtualenv).
SANDBOX_PYTHON = "/opt/openhands/bin/python"

# Where the runner, the job and the outputs live inside a sandbox.
WORK_DIR = "/workspace"

# --- Agent -------------------------------------------------------------------

# Any LiteLLM model string, like anthropic/claude-sonnet-5 or openai/gpt-5.
LLM_MODEL = os.environ.get("LLM_MODEL", "anthropic/claude-sonnet-5")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")

# Stable id of the sandbox-group credential that injects LLM_API_KEY into
# outbound requests to the LLM host. The API never returns the secret value.
LLM_CREDENTIAL_ID = "openhands-llm"

# LiteLLM refuses to send a request when api_key is None, so the runner passes
# this non-secret placeholder when the real key is brokered and not in the env.
LLM_PLACEHOLDER_KEY = "brokered"

# Per-attempt limits passed to OpenHands' Conversation.
MAX_ITERATIONS = int(os.environ.get("MAX_ITERATIONS", "100"))
MAX_BUDGET_USD = float(os.environ.get("MAX_BUDGET_USD", "3.0"))

# Agent attempts per issue: the first run plus retries fed with verify output.
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "3"))

# Upper bound on a diff we accept back from the sandbox. Workflow task
# arguments are capped at 4 MB in total, so stay well under that.
MAX_DIFF_BYTES = 1_000_000

# --- Egress --------------------------------------------------------------------

# Clone over HTTPS. The agent never gets a GitHub token, so this only works for
# public repos; private repos are cloned on the workflow host and copied in.
GITHUB_HOSTS = ["github.com", "codeload.github.com"]

# Package registries the agent and the tests may install from.
REGISTRY_HOSTS = [
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
]

# Known LiteLLM provider prefixes and the API host each one calls.
LLM_PROVIDER_HOSTS = {
    "anthropic": "api.anthropic.com",
    "openai": "api.openai.com",
    "gemini": "generativelanguage.googleapis.com",
    "mistral": "api.mistral.ai",
    "deepseek": "api.deepseek.com",
    "openrouter": "openrouter.ai",
    "groq": "api.groq.com",
}


def llm_hosts(model: str | None = None, base_url: str | None = None) -> list[str]:
    """The hosts the agent's LLM calls need, derived from the model string.

    A base URL (a LiteLLM proxy, a gateway, an OpenAI-compatible server) wins,
    because then that host is the only one the SDK talks to.
    """
    model = LLM_MODEL if model is None else model
    base_url = LLM_BASE_URL if base_url is None else base_url
    if base_url:
        host = urlparse(base_url).hostname
        if not host:
            raise ValueError(f"LLM_BASE_URL has no hostname: {base_url!r}")
        return [host]
    provider = model.split("/", 1)[0] if "/" in model else ""
    if provider in LLM_PROVIDER_HOSTS:
        return [LLM_PROVIDER_HOSTS[provider]]
    if model.startswith(("gpt-", "o1", "o3", "o4")):
        return [LLM_PROVIDER_HOSTS["openai"]]
    if model.startswith("claude"):
        return [LLM_PROVIDER_HOSTS["anthropic"]]
    raise ValueError(
        f"Can't tell which host model {model!r} calls. Set LLM_BASE_URL, or add the "
        "host to EXTRA_EGRESS_HOSTS."
    )


def extra_hosts() -> list[str]:
    """Comma-separated EXTRA_EGRESS_HOSTS, for registries or APIs your repo needs."""
    raw = os.environ.get("EXTRA_EGRESS_HOSTS", "")
    return [h.strip() for h in raw.split(",") if h.strip()]


def agent_egress(model: str | None = None, base_url: str | None = None) -> list[str]:
    """Agent sandbox: GitHub (clone), the LLM provider, package registries."""
    return _dedupe(GITHUB_HOSTS + llm_hosts(model, base_url) + REGISTRY_HOSTS + extra_hosts())


def verify_egress() -> list[str]:
    """Verify sandbox: no LLM provider. It holds no secrets and needs no model."""
    return _dedupe(GITHUB_HOSTS + REGISTRY_HOSTS + extra_hosts())


def _dedupe(hosts: list[str]) -> list[str]:
    return list(dict.fromkeys(hosts))


# How each known provider authenticates. A custom LLM_BASE_URL is treated as an
# OpenAI-compatible gateway (Authorization: Bearer), which is also how LiteLLM
# talks to a proxy in front of Anthropic when the key isn't an sk-ant- key.
BEARER = ("Authorization", "Bearer ${SECRET}")
LLM_PROVIDER_AUTH = {
    "anthropic": ("x-api-key", None),
    "openai": BEARER,
    "gemini": ("x-goog-api-key", None),
    "mistral": BEARER,
    "deepseek": BEARER,
    "openrouter": BEARER,
    "groq": BEARER,
}


def key_in_sandbox() -> bool:
    """True when the operator has opted out of credential brokering."""
    return os.environ.get("LLM_KEY_IN_SANDBOX", "").lower() in {"1", "true", "yes", "on"}


def llm_api_key() -> str:
    key = os.environ.get("LLM_API_KEY", "")
    if not key:
        raise RuntimeError("LLM_API_KEY is not set on the workflow service")
    return key


def target_repo() -> str:
    """Default GitHub repo (owner/name) when an issue doesn't set repo itself."""
    return os.environ.get("TARGET_REPO", "").strip()


def llm_provider(model: str | None = None, base_url: str | None = None) -> str:
    """Provider key used to pick an auth header. 'gateway' if LLM_BASE_URL is set."""
    model = LLM_MODEL if model is None else model
    base_url = LLM_BASE_URL if base_url is None else base_url
    if base_url:
        return "gateway"
    prefix = model.split("/", 1)[0] if "/" in model else ""
    if prefix in LLM_PROVIDER_HOSTS:
        return prefix
    if model.startswith(("gpt-", "o1", "o3", "o4")):
        return "openai"
    if model.startswith("claude"):
        return "anthropic"
    raise ValueError(
        f"Can't tell how to authenticate model {model!r}. Set LLM_BASE_URL, or set "
        "LLM_KEY_IN_SANDBOX=true to pass the key into the sandbox env."
    )


def llm_injection(model: str | None = None, base_url: str | None = None):
    """CredentialInjection for the LLM host, or a ValueError if we can't broker it.

    Imported lazily so this module stays importable without the Render SDK
    (the issue parser and config tests don't need it).
    """
    from render.sandbox import CredentialInjection

    model = LLM_MODEL if model is None else model
    base_url = LLM_BASE_URL if base_url is None else base_url
    provider = llm_provider(model, base_url)
    header, template = BEARER if provider == "gateway" else LLM_PROVIDER_AUTH[provider]
    return CredentialInjection(type="header", name=header, template=template)


# --- Cost --------------------------------------------------------------------
# From https://render.com/docs/sandboxes-limits (public beta, subject to change).
# CPU is billed on actual usage, memory on provisioned size. The estimate below
# assumes full CPU use, so it is an upper bound.

SANDBOX_CPU_USD_PER_HOUR = 0.12
SANDBOX_MEMORY_USD_PER_GB_HOUR = 0.019
SANDBOX_PLANS = {"1c-2g": (1, 2), "2c-4g": (2, 4), "4c-8g": (4, 8), "8c-16g": (8, 16)}


def estimate_sandbox_cost(plan: str, seconds: float) -> float:
    """Upper-bound USD cost of one sandbox running `seconds` on `plan`."""
    if plan not in SANDBOX_PLANS:
        raise ValueError(f"Unknown sandbox plan {plan!r}")
    cpus, memory_gb = SANDBOX_PLANS[plan]
    hours = max(seconds, 0) / 3600
    return round(
        hours * (cpus * SANDBOX_CPU_USD_PER_HOUR + memory_gb * SANDBOX_MEMORY_USD_PER_GB_HOUR), 6
    )
