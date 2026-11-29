import pytest

from workflows import config

# Operator settings that change task behavior. Clear them so a developer's
# shell or .env (a pinned sandbox group, the key-in-sandbox fallback) can't
# make the suite pass or fail differently on their machine.
OPERATOR_ENV = ("SANDBOX_GROUP_ID", "LLM_KEY_IN_SANDBOX", "LLM_BASE_URL", "TARGET_REPO")


@pytest.fixture(autouse=True)
def _clean_operator_env(monkeypatch):
    for key in OPERATOR_ENV:
        monkeypatch.delenv(key, raising=False)
    # config reads these once, at import.
    monkeypatch.setattr(config, "SANDBOX_GROUP_ID", "")
    monkeypatch.setattr(config, "SANDBOX_IMAGE", "")
