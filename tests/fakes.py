"""In-memory stand-ins for the Render Sandboxes client. No account needed."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

from render.sandbox import SandboxExecExit, SandboxExecOutput


@dataclass
class FakeSandboxes:
    exec_results: dict[str, tuple[str, int]] = field(default_factory=dict)
    snapshot_names: list[str] = field(default_factory=list)
    calls: list[tuple] = field(default_factory=list)

    def __post_init__(self):
        self.snapshots = SimpleNamespace(list=self._list_snapshots, create=self._create_snapshot)
        self.credentials = FakeCredentials(self)

    async def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return SimpleNamespace(id=f"sbx-{len(self.calls)}")

    def exec(self, sandbox_id, command):
        self.calls.append(("exec", command))
        output, code = next((v for k, v in self.exec_results.items() if k in command), ("ok\n", 0))

        async def stream():
            yield SandboxExecOutput(stream="stdout", data=output)
            yield SandboxExecOutput(stream="stderr", data="warn\n")
            yield SandboxExecExit(exit_code=code)

        return stream()

    async def copy_to(self, sandbox_id, local_path, remote_path):
        self.calls.append(("copy_to", str(local_path), remote_path))

    async def copy_from(self, sandbox_id, remote_path, local_path):
        self.calls.append(("copy_from", remote_path, str(local_path)))
        return str(local_path)

    async def terminate(self, sandbox_id):
        self.calls.append(("terminate", sandbox_id))

    async def list_groups(self):
        return SimpleNamespace(groups=[SimpleNamespace(id="sbg-1", is_default=True)])

    async def _list_snapshots(self, **kwargs):
        snaps = [SimpleNamespace(id=f"snap-{n}", name=n) for n in self.snapshot_names]
        return SimpleNamespace(snapshots=snaps)

    async def _create_snapshot(self, sandbox_id, **kwargs):
        self.calls.append(("snapshot", sandbox_id, kwargs))
        self.snapshot_names.append(kwargs["name"])
        return SimpleNamespace(id="snap-new")


def fake_client(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(sandboxes=FakeSandboxes(**kwargs))


@dataclass
class StoredCredential:
    id: str
    domain: str
    enabled: bool
    injection: object
    value: str
    versions: int = 1


class FakeCredentials:
    def __init__(self, sandboxes: FakeSandboxes):
        self._sandboxes = sandboxes
        self.store: dict[str, StoredCredential] = {}

    async def create(self, **kwargs):
        from render.client.errors import ClientError

        self._sandboxes.calls.append(("credential.create", kwargs))
        cid = kwargs["credential_id"]
        if cid in self.store:
            raise ClientError("exists", status_code=409)
        self.store[cid] = StoredCredential(
            id=cid,
            domain=kwargs["domain"],
            enabled=kwargs.get("enabled", True),
            injection=kwargs["injection"],
            value=kwargs["value"],
        )
        return self._to_public(self.store[cid])

    async def from_id(self, **kwargs):
        from render.sandbox import CredentialNotFoundError

        self._sandboxes.calls.append(("credential.from_id", kwargs))
        cid = kwargs["credential_id"]
        if cid not in self.store:
            raise CredentialNotFoundError(f"credential {cid} not found", status_code=404)
        return self._to_public(self.store[cid])

    async def update(self, **kwargs):
        from render.sandbox import CredentialNotFoundError

        self._sandboxes.calls.append(("credential.update", kwargs))
        cid = kwargs["credential_id"]
        if cid not in self.store:
            raise CredentialNotFoundError(f"credential {cid} not found", status_code=404)
        cred = self.store[cid]
        if kwargs.get("domain") is not None:
            cred.domain = kwargs["domain"]
        if kwargs.get("injection") is not None:
            cred.injection = kwargs["injection"]
        if kwargs.get("enabled") is not None:
            cred.enabled = kwargs["enabled"]
        if kwargs.get("value") is not None:
            cred.value = kwargs["value"]
            cred.versions += 1
        return self._to_public(cred)

    def _to_public(self, cred: StoredCredential):
        # The real API never returns the secret value.
        return SimpleNamespace(
            id=cred.id,
            domain=cred.domain,
            enabled=cred.enabled,
            injection=cred.injection,
            methods=[],
            paths=[],
            version=SimpleNamespace(id=cred.versions),
        )
