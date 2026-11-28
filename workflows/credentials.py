"""LLM key brokering via the Render Sandboxes credentials API (render 1.11).

A credential on the sandbox group injects LLM_API_KEY into matching outbound
HTTPS requests, so code in the sandbox never sees the secret. The API never
returns secret values. Creating or changing a credential's domain or value
needs a workspace admin.

This is the default path. Set LLM_KEY_IN_SANDBOX=true to pass the key into
the sandbox env instead, if brokering can't cover the provider or the API
isn't available in the workspace.
"""

from __future__ import annotations

import logging

from render import RenderAsync
from render.client.errors import ClientError
from render.sandbox import Credential, CredentialInjection, CredentialNotFoundError

from workflows import config
from workflows.sandbox import sandbox_group_id

log = logging.getLogger(__name__)

FALLBACK_HINT = (
    "Creating or updating a sandbox credential needs a workspace admin, and "
    "the API is still in public beta. Set LLM_KEY_IN_SANDBOX=true to pass the "
    "key into the agent sandbox env instead."
)


def _same_injection(left: CredentialInjection, right: CredentialInjection) -> bool:
    return left.type == right.type and left.name == right.name and left.template == right.template


def _broker_error(exc: Exception) -> RuntimeError:
    return RuntimeError(f"Couldn't set up LLM credential brokering: {exc}. {FALLBACK_HINT}")


async def ensure_llm_credential(client: RenderAsync, *, rotate: bool = False) -> str | None:
    """Create or update the group's LLM credential.

    When rotate is True (prepare_environment), the secret value is rewritten so
    a rotated LLM_API_KEY takes effect. When False (run_agent), the value is
    left alone unless the domain or injection changed, because passing value
    always creates a new version.

    Returns the credential id, or None when LLM_KEY_IN_SANDBOX is set.
    """
    if config.key_in_sandbox():
        config.llm_api_key()  # still required, just not brokered
        log.info("LLM_KEY_IN_SANDBOX is set; the LLM key will enter the agent sandbox env")
        return None

    key = config.llm_api_key()
    injection = config.llm_injection()
    domain = config.llm_hosts()[0]
    group_id = await sandbox_group_id(client)
    creds = client.sandboxes.credentials
    credential_id = config.LLM_CREDENTIAL_ID

    existing = await _get(creds, group_id, credential_id)
    if existing is None:
        try:
            await creds.create(
                sandbox_group_id=group_id,
                credential_id=credential_id,
                domain=domain,
                value=key,
                injection=injection,
                enabled=True,
            )
            log.info("created credential %s for %s in group %s", credential_id, domain, group_id)
            return credential_id
        except ClientError as exc:
            if exc.status_code != 409:
                raise _broker_error(exc) from exc
            # Another run created it first.
            existing = await _get(creds, group_id, credential_id)
            if existing is None:
                raise _broker_error(exc) from exc

    needs_update = (
        rotate
        or existing.domain != domain
        or not _same_injection(existing.injection, injection)
        or not existing.enabled
    )
    if needs_update:
        try:
            await creds.update(
                sandbox_group_id=group_id,
                credential_id=credential_id,
                domain=domain,
                # Only pass value when rotating or the destination changed;
                # passing it always creates a new version.
                value=key if rotate or existing.domain != domain else None,
                injection=injection,
                enabled=True,
            )
        except ClientError as exc:
            raise _broker_error(exc) from exc
        log.info("updated credential %s for %s in group %s", credential_id, domain, group_id)
    return credential_id


async def _get(creds, group_id: str, credential_id: str) -> Credential | None:
    try:
        return await creds.from_id(sandbox_group_id=group_id, credential_id=credential_id)
    except CredentialNotFoundError:
        return None
    except ClientError as exc:
        raise _broker_error(exc) from exc
