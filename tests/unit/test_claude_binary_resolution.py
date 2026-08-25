"""Tests for choosing a runnable Claude Code entrypoint."""

from app.ai import claude_backend_utils


def test_prefers_runnable_project_local_binary(tmp_path, monkeypatch):
    local = tmp_path / 'node_modules' / '.bin' / 'claude'
    local.parent.mkdir(parents=True)
    local.write_text('#!/bin/sh\nexit 0\n')
    local.chmod(0o755)
    monkeypatch.setattr(claude_backend_utils, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setattr(claude_backend_utils.shutil, 'which', lambda _: '/global')

    assert claude_backend_utils.resolve_claude_binary() == str(local)


def test_placeholder_falls_back_to_system_binary(tmp_path, monkeypatch):
    local = tmp_path / 'node_modules' / '.bin' / 'claude'
    local.parent.mkdir(parents=True)
    local.write_text('echo "Error: claude native binary not installed."\n')
    local.chmod(0o755)
    monkeypatch.setattr(claude_backend_utils, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setattr(
        claude_backend_utils.shutil,
        'which',
        lambda name: '/opt/bin/claude' if name == 'claude' else None,
    )

    assert claude_backend_utils.resolve_claude_binary() == '/opt/bin/claude'
