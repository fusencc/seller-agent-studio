"""Workspace assistant profile routing must ignore cc-switch user settings."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.ai.workspace_assistant as ws_mod
from app.ai.workspace_assistant import WorkspaceAgentSession

pytestmark = pytest.mark.unit


async def _capture_command(monkeypatch, tmp_path, profile_id: str) -> list[str]:
    captured: list[str] = []

    async def fake_exec(*args, **_kwargs):
        captured.extend(args)
        proc = MagicMock()
        proc.stdin = MagicMock()
        proc.stdout = MagicMock()
        proc.stderr = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        proc.returncode = 0
        return proc

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setattr(ws_mod, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setattr(
        ws_mod,
        'workspace_manager',
        MagicMock(ensure_init=AsyncMock()),
    )
    monkeypatch.setattr(ws_mod, 'venv_bin_dir', lambda _path: tmp_path / 'none')
    monkeypatch.setattr(
        ws_mod.ProfileManager,
        'get_env_for_profile',
        staticmethod(lambda _profile_id: {}),
    )

    session = WorkspaceAgentSession('session', 'hello', profile_id=profile_id)
    session._send_stdin = AsyncMock()
    session._stream_stderr = AsyncMock()
    session._stream_output = AsyncMock()
    await session.start()
    await asyncio.sleep(0)
    return captured


@pytest.mark.asyncio
async def test_default_workspace_profile_keeps_user_settings(
    monkeypatch, tmp_path
):
    cmd = await _capture_command(monkeypatch, tmp_path, 'default')
    assert '--setting-sources' not in cmd


@pytest.mark.asyncio
async def test_provider_workspace_profile_excludes_user_settings(
    monkeypatch, tmp_path
):
    cmd = await _capture_command(monkeypatch, tmp_path, 'kimi')
    idx = cmd.index('--setting-sources')
    assert cmd[idx + 1] == 'project,local'
