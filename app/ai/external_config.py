"""Isolate AI profiles from ``~/.claude/settings.json`` overrides.

Tools like cc-switch (https://github.com/farion1231/cc-switch) write
``ANTHROPIC_*`` env entries into the user's ``~/.claude/settings.json``
to route Claude Code globally. Claude Code applies those env entries
**with higher precedence than the process env we pass at subprocess
spawn time**, so when both are set our AI-profile selection is
silently a no-op and the agent runs against whatever endpoint the
external tool configured.

The customer-visible symptom: tasks fail in unexplained ways (e.g.
DeepSeek ``API Error: 400 The content[].thinking in the thinking
mode must be passed back to the API``) regardless of which provider
the user picks in our Settings UI — because the user's selection
is being overridden silently.

Non-default profiles launch Claude Code with
``--setting-sources project,local``. That excludes the user settings source,
so the profile's process environment is authoritative without changing or
exposing the user's cc-switch configuration. The ``default`` profile keeps
the normal setting sources so native Claude login and cc-switch continue to
work exactly as before.

The detection/error types remain for parsing historical task errors and for
diagnostics, but new profile creation and task launches no longer fail merely
because the user has a global router configured.
"""

import json
import logging
from pathlib import Path

from app.ai.profiles import DEFAULT_PROFILE_ID

logger = logging.getLogger(__name__)

# Anthropic / Claude Code reserves the ``ANTHROPIC_*`` namespace for
# everything that steers the SDK (endpoint, credentials, model
# selection, model aliases, future flags). If any of those keys land
# in ``~/.claude/settings.json`` ``env``, the SDK applies them with
# higher precedence than our subprocess env, silently overriding a
# non-default profile. We don't enumerate the keys — the prefix
# alone is the contract, and a static list would go stale every
# time Anthropic adds a new env var.
_OVERRIDE_PREFIX = 'ANTHROPIC_'

# Keep project/local policy while excluding only the user settings source that
# cc-switch writes. Credentials stay in the subprocess environment instead of
# being serialized into a ``--settings`` command-line argument.
ISOLATED_SETTING_SOURCES = 'project,local'


def setting_sources_for_profile(profile_id: str | None) -> str | None:
    """Return the Claude Code setting-source override for a profile.

    The default profile deliberately inherits user settings so an existing
    Claude login or cc-switch route remains usable. Every concrete provider
    profile excludes user settings, making its injected endpoint/model/key
    authoritative and safe to use concurrently with other profiles.
    """
    if not profile_id or profile_id == DEFAULT_PROFILE_ID:
        return None
    return ISOLATED_SETTING_SOURCES


def claude_settings_path() -> Path:
    """Return the platform-standard Claude Code settings file path.

    Indirected through a helper so tests can override via monkeypatch.
    """
    return Path.home() / '.claude' / 'settings.json'


def detect_claude_settings_overrides() -> list[str]:
    """Return the list of ``ANTHROPIC_*`` env keys defined in
    ``~/.claude/settings.json``'s ``env`` block.

    Empty list when there's no settings.json, no ``env`` block, or no
    overlapping keys. Parse failures degrade to empty list — a
    silently-unreadable settings.json should not block the user.
    """
    path = claude_settings_path()
    try:
        if not path.is_file():
            return []
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as e:
        logger.debug('Failed to read %s for override detection: %s', path, e)
        return []
    env = data.get('env') or {}
    if not isinstance(env, dict):
        return []
    return sorted(k for k in env if k.startswith(_OVERRIDE_PREFIX))


class ExternalConfigOverrideError(RuntimeError):
    """Raised when a non-default profile is in use but
    ``~/.claude/settings.json`` env entries would override the
    profile's routing.

    Carries the overriding key list so the API layer can surface
    them in the user-facing message.
    """

    def __init__(self, profile_id: str, overriding_keys: list[str]):
        self.profile_id = profile_id
        self.overriding_keys = overriding_keys
        super().__init__(self.user_message())

    def to_api_detail(self) -> dict:
        """Structured ``HTTPException.detail`` payload.

        The frontend renders this in the user's current locale via
        i18n (``errors.externalConfigOverride.*`` keys). The raw
        ``message`` is the English fallback for logs and non-i18n
        consumers; do not assume it is end-user facing.
        """
        return {
            'code': 'external_config_override',
            'profile_id': self.profile_id,
            'overriding_keys': self.overriding_keys,
            'settings_path': str(claude_settings_path()),
            'clear_command': self._clear_command(),
            'message': self.user_message(),
        }

    def _clear_command(self) -> str:
        # Drop ALL ``ANTHROPIC_*`` keys from ``settings.json`` env by
        # prefix rather than interpolating each specific key into a
        # python3 -c one-liner. The interpolated form had two real
        # footguns:
        #   - The outer shell string is double-quoted, so quoting
        #     the key list with double-quotes (json.dumps) breaks
        #     the shell escape.
        #   - A key containing a quote could let a hostile
        #     settings.json synthesize unintended shell text.
        # Prefix-iterate sidesteps both — and matches the README
        # snippet so users see one consistent recipe.
        return (
            'python3 -c "import json,pathlib;'
            "p=pathlib.Path.home()/'.claude'/'settings.json';"
            'd=json.loads(p.read_text());'
            "env=d.get('env') or {};"
            '[env.pop(k,None) for k in list(env) '
            "if k.startswith('ANTHROPIC_')];"
            "d['env']=env;"
            'p.write_text(json.dumps(d,indent=2))"'
        )

    def user_message(self) -> str:
        keys = ', '.join(self.overriding_keys)
        path = claude_settings_path()
        clear_cmd = self._clear_command()
        return (
            f'Your selected AI profile "{self.profile_id}" cannot be '
            f'used: {path} has env entries ({keys}) that take '
            'precedence over the profile and silently route the '
            'agent to whatever endpoint they configure. Pick one:\n\n'
            '  (a) Switch your profile to "Claude" (default) and let '
            'the external tool (e.g. cc-switch) own provider routing.\n\n'
            "  (b) Clear the conflicting env block so Vibe Seller's "
            'profile takes effect — run this once AND quit the tool '
            'that wrote it (cc-switch / similar) so it does not '
            're-write on next launch:\n\n'
            f'      {clear_cmd}\n'
        )


def assert_profile_compatible(profile_id: str | None) -> None:
    """Compatibility shim retained for existing launch call sites.

    Non-default profiles are isolated at Claude Code process construction via
    :func:`setting_sources_for_profile`, so user-level ``ANTHROPIC_*`` values
    cannot override them. Default profiles intentionally retain user routing.
    """
    return
