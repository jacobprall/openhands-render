"""LLM credential brokering: injection mapping and ensure_llm_credential."""

import pytest
from render.sandbox import CredentialInjection

from workflows import config, credentials
from workflows.credentials import ensure_llm_credential

from .fakes import fake_client


@pytest.mark.parametrize(
    ("model", "base_url", "header", "template"),
    [
        ("anthropic/claude-sonnet-5", "", "x-api-key", None),
        ("claude-sonnet-5", "", "x-api-key", None),
        ("openai/gpt-5", "", "Authorization", "Bearer ${SECRET}"),
        ("gpt-5", "", "Authorization", "Bearer ${SECRET}"),
        ("gemini/gemini-3-pro", "", "x-goog-api-key", None),
        ("openrouter/anthropic/claude-sonnet-5", "", "Authorization", "Bearer ${SECRET}"),
        (
            "anthropic/claude-sonnet-5",
            "https://llm.internal.example.com/v1",
            "Authorization",
            "Bearer ${SECRET}",
        ),
    ],
)
def test_injection_matches_what_litellm_sends(model, base_url, header, template):
    injection = config.llm_injection(model, base_url)
    assert injection == CredentialInjection(type="header", name=header, template=template)


def test_unknown_model_without_a_gateway_cannot_be_brokered():
    with pytest.raises(ValueError, match="LLM_KEY_IN_SANDBOX"):
        config.llm_injection("mystery-model")


def test_key_in_sandbox_flag(monkeypatch):
    monkeypatch.delenv("LLM_KEY_IN_SANDBOX", raising=False)
    assert config.key_in_sandbox() is False
    monkeypatch.setenv("LLM_KEY_IN_SANDBOX", "true")
    assert config.key_in_sandbox() is True


async def test_ensure_creates_the_credential(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-secret")
    monkeypatch.delenv("LLM_KEY_IN_SANDBOX", raising=False)
    client = fake_client()
    assert await ensure_llm_credential(client, rotate=True) == "openhands-llm"
    created = next(c[1] for c in client.sandboxes.calls if c[0] == "credential.create")
    assert created["sandbox_group_id"] == "sbg-1"
    assert created["domain"] == "api.anthropic.com"
    assert created["value"] == "sk-secret"
    assert created["injection"].name == "x-api-key"
    assert created["injection"].template is None
    assert created["enabled"] is True
    # The public object the API would return has no value attribute holding the secret.
    stored = client.sandboxes.credentials.store["openhands-llm"]
    public = await client.sandboxes.credentials.from_id(
        sandbox_group_id="sbg-1", credential_id="openhands-llm"
    )
    assert not hasattr(public, "value")
    assert stored.value == "sk-secret"


async def test_ensure_updates_value_only_when_rotating(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-new")
    monkeypatch.delenv("LLM_KEY_IN_SANDBOX", raising=False)
    client = fake_client()
    await ensure_llm_credential(client, rotate=True)
    client.sandboxes.credentials.store["openhands-llm"].value = "sk-old"
    client.sandboxes.credentials.store["openhands-llm"].versions = 1

    await ensure_llm_credential(client, rotate=False)
    assert client.sandboxes.credentials.store["openhands-llm"].value == "sk-old"
    assert client.sandboxes.credentials.store["openhands-llm"].versions == 1
    assert not any(c[0] == "credential.update" for c in client.sandboxes.calls)

    await ensure_llm_credential(client, rotate=True)
    assert client.sandboxes.credentials.store["openhands-llm"].value == "sk-new"
    assert client.sandboxes.credentials.store["openhands-llm"].versions == 2


async def test_ensure_updates_when_the_provider_changes(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-openai")
    monkeypatch.delenv("LLM_KEY_IN_SANDBOX", raising=False)
    client = fake_client()
    await ensure_llm_credential(client, rotate=True)
    monkeypatch.setattr(config, "LLM_MODEL", "openai/gpt-5")
    await ensure_llm_credential(client, rotate=False)
    update = next(c[1] for c in client.sandboxes.calls if c[0] == "credential.update")
    assert update["domain"] == "api.openai.com"
    assert update["injection"].name == "Authorization"
    assert update["value"] == "sk-openai"  # destination changed, so rotate the secret too


async def test_create_conflict_then_fetch(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-secret")
    monkeypatch.delenv("LLM_KEY_IN_SANDBOX", raising=False)
    client = fake_client()
    creds = client.sandboxes.credentials
    from_id_calls = {"n": 0}
    real_from_id = creds.from_id
    real_create = creds.create

    async def from_id_once_missing(**kwargs):
        from_id_calls["n"] += 1
        if from_id_calls["n"] == 1:
            from render.sandbox import CredentialNotFoundError

            raise CredentialNotFoundError("missing", status_code=404)
        return await real_from_id(**kwargs)

    async def create_conflict(**kwargs):
        from render.client.errors import ClientError

        # Pretend a concurrent create succeeded first.
        await real_create(**kwargs)
        raise ClientError("exists", status_code=409)

    creds.from_id = from_id_once_missing
    creds.create = create_conflict
    assert await ensure_llm_credential(client, rotate=False) == "openhands-llm"
    assert "openhands-llm" in creds.store


async def test_api_errors_do_not_silently_fall_back(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-secret")
    monkeypatch.delenv("LLM_KEY_IN_SANDBOX", raising=False)
    client = fake_client()

    async def forbidden(**kwargs):
        from render.client.errors import ClientError

        raise ClientError("need admin", status_code=403)

    client.sandboxes.credentials.from_id = forbidden
    with pytest.raises(RuntimeError, match="LLM_KEY_IN_SANDBOX"):
        await ensure_llm_credential(client)


async def test_opt_out_skips_the_api(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-secret")
    monkeypatch.setenv("LLM_KEY_IN_SANDBOX", "true")
    client = fake_client()
    assert await ensure_llm_credential(client, rotate=True) is None
    assert client.sandboxes.calls == []


# Keep credentials imported so ruff doesn't flag it if we only use ensure.
assert credentials.FALLBACK_HINT
