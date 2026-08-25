"""Workflow tests for profile isolation from cc-switch user settings.

Non-default profiles launch Claude Code without the user settings source, so
global ``ANTHROPIC_*`` routing must not block profile CRUD or task execution.
"""

import json

import pytest

from app.ai.profiles import ProfileManager
from tests.workflow.conftest import wait_for_task

pytestmark = pytest.mark.workflow


@pytest.fixture
def claude_settings_with_override(monkeypatch, tmp_path):
    """Redirect ``claude_settings_path()`` at a tmp file the test
    populates with an override. Returns the path."""
    path = tmp_path / 'settings.json'
    path.write_text(
        json.dumps({
            'env': {
                'ANTHROPIC_BASE_URL': 'https://cc-switch.example/api',
                'ANTHROPIC_AUTH_TOKEN': 'sk-fake',
            }
        })
    )
    monkeypatch.setattr(
        'app.ai.external_config.claude_settings_path', lambda: path
    )
    return path


@pytest.fixture
def claude_settings_clean(monkeypatch, tmp_path):
    """Redirect at a tmp settings.json with no env block."""
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'model': 'opus'}))
    monkeypatch.setattr(
        'app.ai.external_config.claude_settings_path', lambda: path
    )
    return path


class TestProfileRouterAllowsNonDefaultUnderOverride:
    """Profile CRUD is safe because runtime routing is isolated."""

    async def test_create_non_default_profile_succeeds(
        self, admin_client, claude_settings_with_override
    ):
        r = await admin_client.post(
            '/api/profiles',
            json={
                'id': 'deepseek',
                'name': 'DeepSeek',
                'env': {
                    'ANTHROPIC_BASE_URL': 'https://api.deepseek.com/anthropic'
                },
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()['id'] == 'deepseek'

    async def test_set_default_non_default_profile_succeeds(
        self, admin_client, claude_settings_with_override
    ):
        ProfileManager.create_profile(
            profile_id='custom-deepseek',
            name='Custom DeepSeek',
            env={'ANTHROPIC_BASE_URL': 'https://api.deepseek.com/anthropic'},
        )
        r = await admin_client.patch(
            '/api/profiles/custom-deepseek/set-default'
        )
        assert r.status_code == 200, r.text
        assert r.json()['default_profile_id'] == 'custom-deepseek'

    async def test_default_profile_always_allowed(
        self, admin_client, claude_settings_with_override
    ):
        """The escape hatch — ``default`` profile must be settable
        as default even with overrides present, since that's the
        documented way to let cc-switch own routing."""
        r = await admin_client.patch('/api/profiles/default/set-default')
        assert r.status_code == 200
        assert r.json()['default_profile_id'] == 'default'


class TestProfileRouterAllowsWhenNoOverride:
    """Sanity check: with a clean settings.json the profile router
    behaves normally."""

    async def test_create_non_default_profile_succeeds(
        self, admin_client, claude_settings_clean
    ):
        r = await admin_client.post(
            '/api/profiles',
            json={
                'id': 'deepseek-clean',
                'name': 'DeepSeek (clean)',
                'env': {
                    'ANTHROPIC_BASE_URL': 'https://api.deepseek.com/anthropic'
                },
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()['id'] == 'deepseek-clean'


class TestTaskRunsUnderOverride:
    """A global route does not block an isolated provider task."""

    async def test_non_default_profile_task_completes(
        self, admin_client, claude_settings_with_override, install_fake_agent
    ):
        # Pre-create the conflicting profile via ProfileManager so
        # we can exercise the task runner's check, not the route's.

        ProfileManager.create_profile(
            profile_id='task-deepseek',
            name='Task DeepSeek',
            env={'ANTHROPIC_BASE_URL': 'https://api.deepseek.com/anthropic'},
        )

        store_r = await admin_client.post(
            '/api/stores', json={'name': 'override-store'}
        )
        store_id = store_r.json()['id']

        r = await admin_client.post(
            '/api/tasks',
            json={
                'title': 'Will fail fast',
                'plan_mode': False,
                'store_id': store_id,
                # NB: TaskCreate uses ``profile_id`` (not
                # ``ai_profile_id``) — the router maps it onto
                # ``Task.ai_profile_id``.
                'profile_id': 'task-deepseek',
            },
        )
        assert r.status_code == 200
        task_id = r.json()['id']

        data = await wait_for_task(admin_client, task_id)
        assert data['status'] == 'completed'
        assert data['error_category'] is None

    async def test_task_runs_when_default_profile_even_under_override(
        self, admin_client, claude_settings_with_override, install_fake_agent
    ):
        """The escape hatch end-to-end: a task on the ``default``
        profile runs to completion even when settings.json has
        overrides — because cc-switch is the intended owner."""
        store_r = await admin_client.post(
            '/api/stores', json={'name': 'default-profile-store'}
        )
        store_id = store_r.json()['id']

        r = await admin_client.post(
            '/api/tasks',
            json={
                'title': 'Should complete on default',
                'plan_mode': False,
                'store_id': store_id,
                'profile_id': 'default',
            },
        )
        assert r.status_code == 200
        data = await wait_for_task(admin_client, r.json()['id'])
        assert data['status'] == 'completed'
