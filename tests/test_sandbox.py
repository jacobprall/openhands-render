from workflows import config
from workflows import sandbox as sb

from .fakes import fake_client


def test_network_policy_is_an_allow_list():
    policy = sb.network_policy(["github.com", "pypi.org"])
    assert policy.type == "allow-list"
    assert [r.domain for r in policy.rules] == ["github.com", "pypi.org"]


def test_snapshot_name_tracks_setup_files(tmp_path, monkeypatch):
    for name in sb.SETUP_FILES:
        (tmp_path / name).write_text(name)
    monkeypatch.setattr(sb, "SANDBOX_DIR", tmp_path)
    first = sb.snapshot_name()
    assert first == sb.snapshot_name()
    assert first.startswith("openhands-env-")
    (tmp_path / "requirements.txt").write_text("openhands-sdk==9.9.9")
    assert sb.snapshot_name() != first


async def test_create_from_snapshot_with_egress_and_env(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_IMAGE", "")
    client = fake_client()
    box = await sb.Sandbox.create(
        client, name="n", egress=["github.com"], env={"A": "1"}, timeout_seconds=600
    )
    _, kwargs = client.sandboxes.calls[0]
    assert kwargs["snapshot_name"] == sb.snapshot_name()
    assert "image" not in kwargs
    assert kwargs["network_policy"].type == "allow-list"
    assert kwargs["idle_timeout_seconds"] == 0
    assert kwargs["timeout_seconds"] == 600
    assert kwargs["env"] == {"A": "1"}
    async with box:
        pass
    assert client.sandboxes.calls[-1] == ("terminate", box.id)


async def test_create_from_custom_image(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_IMAGE", "openhands-sandbox")
    client = fake_client()
    await sb.Sandbox.create(client, name="n", egress=[], timeout_seconds=600)
    _, kwargs = client.sandboxes.calls[0]
    assert kwargs["image"] == "openhands-sandbox"
    assert "snapshot_name" not in kwargs


async def test_exec_collects_streams_and_exit_code():
    client = fake_client(exec_results={"pytest": ("1 failed\n", 1)})
    box = sb.Sandbox(client, "sbx-1", "1c-2g")
    seen = []
    result = await box.exec("pytest -q", on_output=lambda s, c: seen.append(s))
    assert not result.ok
    assert result.exit_code == 1
    assert result.stdout == "1 failed\n"
    assert result.stderr == "warn\n"
    assert "1 failed" in result.tail()
    assert seen == ["stdout", "stderr"]


async def test_ensure_snapshot_reuses_existing(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_IMAGE", "")
    client = fake_client(snapshot_names=[sb.snapshot_name()])
    assert await sb.ensure_snapshot(client) == sb.snapshot_name()
    assert not [c for c in client.sandboxes.calls if c[0] == "create"]


async def test_ensure_snapshot_builds_once_and_terminates(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_IMAGE", "")
    client = fake_client()
    name = await sb.ensure_snapshot(client)
    calls = client.sandboxes.calls
    assert calls[0][0] == "create" and calls[0][1]["network_policy"] == "allow-all"
    assert {c[2] for c in calls if c[0] == "copy_to"} == {
        "/opt/openhands-setup/setup.sh",
        "/opt/openhands-setup/requirements.txt",
    }
    assert any(c[0] == "exec" and "setup.sh" in c[1] for c in calls)
    snapshot = next(c for c in calls if c[0] == "snapshot")
    assert snapshot[2]["kind"] == "filesystem" and snapshot[2]["name"] == name
    assert calls[-1][0] == "terminate"


async def test_ensure_snapshot_is_skipped_for_custom_images(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_IMAGE", "openhands-sandbox")
    client = fake_client()
    assert await sb.ensure_snapshot(client) == "openhands-sandbox"
    assert client.sandboxes.calls == []
