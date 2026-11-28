import pytest

from workflows import config


@pytest.mark.parametrize(
    ("model", "host"),
    [
        ("anthropic/claude-sonnet-5", "api.anthropic.com"),
        ("openai/gpt-5", "api.openai.com"),
        ("gpt-5", "api.openai.com"),
        ("claude-sonnet-5", "api.anthropic.com"),
        ("gemini/gemini-3-pro", "generativelanguage.googleapis.com"),
        ("openrouter/anthropic/claude-sonnet-5", "openrouter.ai"),
    ],
)
def test_llm_hosts_from_model(model, host):
    assert config.llm_hosts(model) == [host]


def test_base_url_wins():
    hosts = config.llm_hosts("anthropic/claude-sonnet-5", "https://llm.internal.example.com/v1")
    assert hosts == ["llm.internal.example.com"]


def test_unknown_model_is_an_error_not_a_silent_gap():
    with pytest.raises(ValueError, match="EXTRA_EGRESS_HOSTS"):
        config.llm_hosts("mystery-model")


def test_agent_egress_has_github_llm_and_registries(monkeypatch):
    monkeypatch.setenv("EXTRA_EGRESS_HOSTS", "crates.io, pypi.org")
    hosts = config.agent_egress("anthropic/claude-sonnet-5", "")
    assert "github.com" in hosts
    assert "api.anthropic.com" in hosts
    assert "files.pythonhosted.org" in hosts
    assert "crates.io" in hosts
    assert len(hosts) == len(set(hosts))


def test_verify_egress_never_reaches_the_llm_provider(monkeypatch):
    monkeypatch.delenv("EXTRA_EGRESS_HOSTS", raising=False)
    hosts = config.verify_egress()
    assert not set(hosts) & set(config.LLM_PROVIDER_HOSTS.values())


def test_sandbox_cost_matches_published_hourly_price():
    # 1c-2g lists $0.12/CPU-hour + $0.038/hour (2 GB x $0.019).
    assert config.estimate_sandbox_cost("1c-2g", 3600) == pytest.approx(0.158)
    assert config.estimate_sandbox_cost("2c-4g", 1800) == pytest.approx((0.24 + 0.076) / 2)
    assert config.estimate_sandbox_cost("2c-4g", -5) == 0


def test_unknown_plan():
    with pytest.raises(ValueError):
        config.estimate_sandbox_cost("16c-64g", 60)
