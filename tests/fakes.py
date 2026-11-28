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
