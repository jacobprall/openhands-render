"""Create, exec, copy and terminate helpers around the Render Sandboxes SDK.

Everything here runs on the workflow host. The host holds RENDER_API_KEY and
drives sandboxes through the SDK; the key never enters a sandbox.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from render import RenderAsync
from render.sandbox import (
    EgressRule,
    NetworkPolicy,
    SandboxExecExit,
    SandboxExecOutput,
    SandboxWaitOptions,
)

from workflows import config

log = logging.getLogger(__name__)

SANDBOX_DIR = Path(__file__).resolve().parent.parent / "sandbox"
SETUP_FILES = ("setup.sh", "requirements.txt")
TIMEOUT_EXIT_CODES = {124, 137}


def network_policy(hosts: list[str]) -> NetworkPolicy:
    """An allow-list policy: the sandbox can open HTTPS connections to these hosts only."""
    return NetworkPolicy(type="allow-list", rules=[EgressRule(domain=h) for h in hosts])


def snapshot_name() -> str:
    """Name the environment snapshot after the files that build it.

    Changing setup.sh or the pinned SDK versions changes the name, so the next
    run builds a fresh snapshot instead of reusing a stale one.
    """
    digest = hashlib.sha256()
    for name in SETUP_FILES:
        digest.update(name.encode())
        digest.update((SANDBOX_DIR / name).read_bytes())
    return f"openhands-env-{digest.hexdigest()[:12]}"


async def sandbox_group_id(client: RenderAsync) -> str:
    """The group sandboxes and the LLM credential share.

    SANDBOX_GROUP_ID wins when set; otherwise the workspace default group.
    Credentials apply to every sandbox in the group, so agent and verify
    sandboxes must use the same one, and so must the snapshot.
    """
    override = os.environ.get("SANDBOX_GROUP_ID") or config.SANDBOX_GROUP_ID
    if override:
        return override
    groups = await client.sandboxes.list_groups()
    default = next((g for g in groups.groups if g.is_default), None)
    if default is None:
        raise RuntimeError("This workspace has no default sandbox group. Set SANDBOX_GROUP_ID.")
    return default.id


@dataclass
class ExecResult:
    exit_code: int | None
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    @property
    def timed_out(self) -> bool:
        return self.exit_code in TIMEOUT_EXIT_CODES

    def tail(self, chars: int = 4000) -> str:
        """The end of the combined output, which is where test failures show up."""
        combined = self.stdout + ("\n" + self.stderr if self.stderr else "")
        return combined[-chars:]


@dataclass
class Sandbox:
    """One sandbox, used as an async context manager so it is always terminated."""

    client: RenderAsync
    id: str
    plan: str
    started_at: float = field(default_factory=time.monotonic)

    @classmethod
    async def create(
        cls,
        client: RenderAsync,
        *,
        name: str,
        egress: list[str],
        env: dict[str, str] | None = None,
        timeout_seconds: int,
        plan: str = config.SANDBOX_PLAN,
    ) -> Sandbox:
        """Start a sandbox from the custom image, or from the environment snapshot."""
        source: dict[str, str] = (
            {"image": config.SANDBOX_IMAGE}
            if config.SANDBOX_IMAGE
            else {"snapshot_name": snapshot_name()}
        )
        group_id = await sandbox_group_id(client)
        sandbox = await client.sandboxes.create(
            name=name,
            plan=plan,
            timeout_seconds=timeout_seconds,
            # Every step is an open exec or a file transfer, so idle suspend
            # would never help; timeout_seconds bounds the lifetime instead.
            idle_timeout_seconds=0,
            network_policy=network_policy(egress),
            env=env or {},
            sandbox_group_id=group_id,
            wait=SandboxWaitOptions(timeout_seconds=180),
            **source,
        )
        log.info("created sandbox %s (%s, %s)", sandbox.id, name, plan)
        return cls(client, sandbox.id, plan)

    async def __aenter__(self) -> Sandbox:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.terminate()

    @property
    def elapsed_seconds(self) -> float:
        return time.monotonic() - self.started_at

    async def exec(
        self,
        command: str,
        *,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ExecResult:
        """Run `bash -c command` and stream its output as it arrives.

        A non-zero exit is returned, not raised. on_output gets (stream, chunk);
        by default chunks go to the task log, so they show up live in the
        Render Dashboard.
        """
        emit = on_output or self._log_output
        stdout: list[str] = []
        stderr: list[str] = []
        exit_code: int | None = None
        async for event in self.client.sandboxes.exec(self.id, command):
            if isinstance(event, SandboxExecOutput):
                (stderr if event.stream == "stderr" else stdout).append(event.data)
                emit(event.stream, event.data)
            elif isinstance(event, SandboxExecExit):
                exit_code = event.exit_code
        return ExecResult(exit_code, "".join(stdout), "".join(stderr))

    def _log_output(self, stream: str, chunk: str) -> None:
        for line in chunk.rstrip("\n").splitlines():
            log.info("[%s %s] %s", self.id, stream, line)

    async def copy_to(self, local_path: str | os.PathLike[str], remote_path: str) -> None:
        await self.client.sandboxes.copy_to(self.id, local_path, remote_path)

    async def copy_from(self, remote_path: str, local_path: str | os.PathLike[str]) -> str:
        return await self.client.sandboxes.copy_from(self.id, remote_path, local_path)

    async def terminate(self) -> None:
        try:
            await self.client.sandboxes.terminate(self.id)
            log.info("terminated sandbox %s after %.0fs", self.id, self.elapsed_seconds)
        except Exception:
            log.exception(
                "could not terminate sandbox %s; it stops at its timeout, or run: "
                "render sandboxes stop %s --confirm",
                self.id,
                self.id,
            )


# --- Environment snapshot ------------------------------------------------------


async def find_snapshot(client: RenderAsync, name: str) -> str | None:
    """Return the id of an available snapshot called `name` in the default group."""
    group_id = await sandbox_group_id(client)
    page = await client.sandboxes.snapshots.list(
        sandbox_group_id=group_id, status="available", limit=100
    )
    return next((s.id for s in page.snapshots if s.name == name), None)


async def ensure_snapshot(client: RenderAsync) -> str:
    """Build the environment snapshot once; later runs start from it warm.

    No-op when SANDBOX_IMAGE is set, because the image already has everything.
    """
    if config.SANDBOX_IMAGE:
        return config.SANDBOX_IMAGE
    name = snapshot_name()
    if await find_snapshot(client, name):
        log.info("snapshot %s is available", name)
        return name

    log.info("building snapshot %s (takes a few minutes, once)", name)
    group_id = await sandbox_group_id(client)
    sandbox = await client.sandboxes.create(
        name="openhands-env-build",
        plan=config.SANDBOX_PLAN,
        timeout_seconds=1800,
        # Only setup.sh from this repo runs here: no agent, no secrets. It needs
        # Debian mirrors, the Python downloads uv fetches, and PyPI, so it gets
        # open egress. Agent and verify sandboxes always use an allow-list.
        network_policy="allow-all",
        sandbox_group_id=group_id,
        wait=SandboxWaitOptions(timeout_seconds=180),
    )
    async with Sandbox(client, sandbox.id, config.SANDBOX_PLAN) as box:
        await box.exec("mkdir -p /opt/openhands-setup")
        for file in SETUP_FILES:
            await box.copy_to(SANDBOX_DIR / file, f"/opt/openhands-setup/{file}")
        result = await box.exec("bash /opt/openhands-setup/setup.sh")
        if not result.ok:
            raise RuntimeError(f"setup.sh failed (exit {result.exit_code}):\n{result.tail()}")
        # A filesystem snapshot can start sandboxes on any plan. ttl_seconds=0
        # keeps it until you delete it.
        await client.sandboxes.snapshots.create(
            box.id,
            kind="filesystem",
            name=name,
            ttl_seconds=0,
            wait=SandboxWaitOptions(timeout_seconds=900),
        )
    log.info("snapshot %s is ready", name)
    return name
