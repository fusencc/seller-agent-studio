# Backend

Python FastAPI backend serving the REST API, managing browser sessions, and executing tasks.

## Entry Point

- **`main.py`** — FastAPI app setup, CORS middleware, router registration, lifespan (DB init on startup)
- **`config.py`** — Paths (`BASE_DIR`, `DATA_DIR`, `SCREENSHOTS_DIR`, `DB_PATH`), `DATABASE_URL`, default user constants, env vars
- **`database.py`** — SQLAlchemy async engine, session factory, `init_db()` (creates tables + seeds default user), `get_db()` dependency

## Modules

| Directory | Purpose |
|-----------|---------|
| `models/` | SQLAlchemy ORM models (DB schema) |
| `models/base.py` | SQLAlchemy declarative `Base` (decoupled from `database.py` to break circular imports) |
| `task_runner.py` | Task prompt assembly + execution pipelines (extracted from `routers/tasks.py`) |
| `schemas/` | Pydantic request/response schemas |
| `routers/` | FastAPI route handlers (API endpoints) |
| `browser/` | Pluggable browser backends + session management |
| `ai/` | AI agent abstraction (Claude Code CLI backend) |
| `executor/` | Legacy browser task runner (deprecated — browser automation now via browser-use CLI) |
| `events/` | SSE event bus for real-time streaming |
| `events_system/` | Business event extraction + sync backends |
| `channels/` | Message channel integrations (IMAP, WeCom) |
| `scheduler/` | Task scheduling (cron, fan-out, concurrent per-store queue) |
| `workspace/` | Workspace management (~/.vibe-seller/) |
| `knowledge/` | Project knowledge files (synced to workspace) |
| `skills/` | Built-in skills (synced to workspace) |
| `prompts/` | LLM system prompts (loaded at import time) |
| `plugins.py` | Plugin framework (IoC registry) — core reads gates/guards/backends/skills/services from here instead of hardcoding them. See [Plugin Framework](#plugin-framework). |
| `builtin_plugin.py` | The OSS "builtin plugin" — registers every core contribution through the plugin API. |
| `utils/` | Shared utilities (crypto, etc.) |
| `platform.py` | Cross-platform abstractions (Windows/macOS/Linux) — psutil-based process management (`kill_process`, `find_processes_by_pattern`, `reap_task_agents`, `collect_agent_descendants`), venv path helpers (`Scripts/` vs `bin/`, `venv_python`, `venv_executable`), `prepend_to_path` (uses `os.pathsep`), `safe_chmod` (no-op on Windows). Centralises every platform difference so the rest of the code stays platform-agnostic. See [Cross-platform support](subsystems.md#cross-platform-support-native-windows). |

### Shutdown cleanup — reaping task agents

A running task is a `claude -p` subprocess tree (claude → MCP server →
`skill_cli.daemon` → browser-use). Stopping the server must take that
whole tree down; a survivor keeps calling `POST /stores/<id>/browser/start`
on the next server and, because the anti-detect browser client is a
single shared process, competing survivors thrash it. Two layers ensure
no orphans:

- **`ClaudeCodeBackend.stop_all()`** (`ai/claude_backend_manager.py`) —
  stops every running `AgentSession` (each `stop()` killpg's its subtree;
  Windows uses `taskkill /F /T` via `process_utils.taskkill_tree`).
  Wired into `main.py`'s `lifespan` shutdown so a graceful SIGTERM never
  orphans an agent.
- **`platform.reap_task_agents(pids=None)`** — a process-level backstop
  for the paths that bypass graceful shutdown (a SIGKILL of the server;
  Windows `TerminateProcess` from `vibe-seller stop` / the tray
  quit-restart). Matches the headless-agent, `skill_cli.daemon`, and
  running-wrapper signatures and kills each with its child tree.
  `vibe-seller stop` scopes it with `collect_agent_descendants(server_pid)`
  (snapshotted before the kill) so a second server instance's agents are
  left alone.

## Request Flow

```
Client Request
    → FastAPI Router (app/routers/)
    → Pydantic Schema validation (app/schemas/)
    → SQLAlchemy Model CRUD (app/models/)
    → BrowserManager (app/browser/) if browser needed
    → AI Agent (app/ai/) for task execution
    → EventBus (app/events/) for real-time updates
    → SSE stream back to client
```

## Database Models

SQLAlchemy 2.0 ORM models. All extend `Base` from `app/database.py`.

| Model | Table | Description |
|-------|-------|-------------|
| `AppSettings` | `app_settings` | Key-value app settings (`auth_required`, `admin_credentials_set`, `max_agent_concurrency`, `default_schedule_phase_mode`, `default_schedule_timezone`, `task_retention_days`, `google_workspace_enabled`) |
| `User` | `users` | Team members with JWT auth. `username` (unique, required), `email` (unique, nullable, validated). Login by username or email. Admin seeds from env (`ADMIN_USERNAME`, `ADMIN_EMAIL`). Per-user prefs: `plan_mode_default`, `debug_mode`, `default_profile_id`, `sync_profile_to_schedules` (re-pin owned schedules on default-profile change — see [subsystems.md § Schedule AI profile resolution](subsystems.md#schedule-ai-profile-resolution)). |
| `Store` | `stores` | E-commerce stores with browser config |
| `BrowserSession` | `browser_sessions` | Active browser sessions per store |
| `Task` | `tasks` | Units of work created by users |
| `TaskStep` | `task_steps` | Individual steps within a task execution |
| `Screenshot` | `screenshots` | Browser screenshot references (file paths on disk) |
| `TaskLog` | `task_logs` | Execution log entries |
| `TaskAttachment` | `task_attachments` | File attachments for tasks |
| `TaskMessage` | `task_messages` | Agent chat history per task |
| `ZiniaoAccount` | `ziniao_accounts` | Ziniao anti-detect browser accounts |
| `Event` | `events` | Business events (deadlines, campaigns, cases) |
| `EventActivity` | `event_activities` | Activity timeline entries per event |
| `Schedule` | `schedules` | Recurring task schedules (daily/weekly/monthly, store-specific or all-stores) |
| `ScheduleState` | `schedule_state` | Agent-managed cross-run cursor per schedule (`schedule_id`, `key`) → `value`. Lets one scheduled run persist a watermark (e.g. last processed email date) for the next run to resume from. |
| `EmailAccount` | `email_accounts` | Email accounts with Fernet-encrypted IMAP passwords |
| `StoreEmailLink` | `store_email_links` | Many-to-many store↔email with watermark tracking |
| `AIProfile` | `ai_profiles` | AI agent configuration profiles |

### Key Fields

**Task**: `store_id`, `status`, `plan`, `result`, `todos` (JSON), `plan_mode`, `wait_condition` (JSON), `ai_profile_id` (FK), `batch_id`, `platform`, `country`

**Store**: `browser_backend` (`"chrome"` | `"ziniao"`), `browser_config` (JSON), `platforms` (JSON), `countries` (JSON), `platform_countries` (JSON — platform→country mapping)

**BrowserSession**: `store_id` (UNIQUE), `cdp_port`, `proxy_port`, `chrome_pid`, `status`

## Pydantic Schemas

Request/response schemas in `app/schemas/`. Key conventions:
- Schemas mirror model fields but handle JSON parsing (models store JSON as TEXT, schemas use native Python types)
- Response schemas use `Config.from_attributes = True` for ORM → schema conversion
- Request schemas only include user-provided fields (IDs and timestamps are auto-generated)

## External Config Isolation (`ai/external_config.py`)

External tools such as cc-switch may write `ANTHROPIC_*` routing into `~/.claude/settings.json`. The default Claude profile intentionally retains the normal Claude Code setting sources and can therefore reuse that route or an existing Anthropic login. Non-default profiles add `--setting-sources project,local`, excluding only the user settings source so the selected profile's subprocess environment remains authoritative. This preserves project/local task policy, keeps credentials out of command-line arguments, and lets concurrent Kimi/DeepSeek/etc. tasks use independent routes without changing global configuration.

| Symbol | Purpose |
|---|---|
| `detect_claude_settings_overrides()` | Returns the sorted list of `ANTHROPIC_*` keys present in `settings.json`'s `env` block. Prefix-match (no hardcoded enumeration) so a future Anthropic env var is caught automatically. |
| `setting_sources_for_profile(profile_id)` | Returns `None` for the default profile and `project,local` for concrete provider profiles. Both task Agent and workspace-assistant launch paths use it. |
| `assert_profile_compatible(profile_id)` | Backward-compatible no-op retained at existing call sites; isolation at process construction now makes non-default profiles compatible with user-level routing. |
| `ExternalConfigOverrideError.to_api_detail()` | Retained so historical task errors remain parseable by older/newer frontends. New isolated launches do not emit it merely because cc-switch is configured. |

### Wired into

- `ai/claude_backend.py` — task Agent sessions exclude user settings for every non-default profile.
- `ai/workspace_assistant.py` — the knowledge workspace assistant follows the same profile isolation rule.
- `routers/profiles.py` and task-runner call sites keep the compatibility shim, so no API contract or historical error parsing needs a migration.

### Test surface

- `tests/unit/test_external_config.py` — detection plus default/non-default setting-source selection.
- `tests/unit/test_mcp_isolation.py` and `tests/unit/test_workspace_profile_isolation.py` — command construction for task Agent and workspace assistant.
- `tests/workflow/test_wf_external_config_override.py` — profile CRUD and task execution remain available when user-level routing exists.

## Profile Endpoint Validation (`ai/profile_validation.py`)

Every non-`default` profile routes the agent through an Anthropic Messages endpoint declared in the profile's `env` (`ANTHROPIC_BASE_URL` + a token + `ANTHROPIC_MODEL`). Most providers expose that protocol directly. Kimi Open Platform exposes OpenAI Chat Completions only, so its base URL is the loopback adapter in `routers/kimi_openai.py`; `ai/openai_anthropic_adapter.py` translates requests and responses before forwarding to Moonshot. Nothing used to check that those values actually work together, so a typo'd base URL, a wrong/expired key, or a retired model all saved cleanly and only surfaced later as an opaque agent error. This module lets the config page probe the complete route on save.

`validate_profile_env(env, *, client=None)` (async) makes one minimal `/v1/messages` request against the profile's own endpoint and returns a `ProfileValidationResult`:

| Field | Meaning |
|---|---|
| `ok` | The gate the router/UI enforces. |
| `code` | Stable machine-readable outcome: `ok`, `no_endpoint` (native Claude — no base URL, no-op pass), `missing_key`, `missing_model`, `unreachable`, `auth`, `not_found`, `http_error`, `protocol`. |
| `error` | Human-facing message, often the provider's own text (e.g. a retired model id) — the stale-model signal. |
| `reported_model` | The `model` string the endpoint echoed back on success. Reveals silent fallbacks: lenient providers (e.g. MiniMax) 200 on an unknown model and report the real served model instead of rejecting. |

Design notes:

- Auth mirrors Claude Code so a pass here means a pass at runtime: `ANTHROPIC_AUTH_TOKEN` → `Authorization: Bearer`, `ANTHROPIC_API_KEY` → `x-api-key` (both if both set). The token is **never logged**.
- No `ANTHROPIC_BASE_URL` → no-op pass (`no_endpoint`): the native-Claude/`default` shape has no third-party endpoint to probe.
- `client` is injectable so unit tests drive it with an `httpx.MockTransport`.

### Wired into

- `routers/profiles.py` — `POST /api/profiles/validate` calls it and returns `result.to_dict()` (always HTTP 200; verdict in the body). Persistence-free — the endpoint never writes a profile. See [api.md](api.md#profilespy--ai-agent-profiles).
- `frontend/src/components/ProfileModal.tsx` — the save handler awaits `/api/profiles/validate` first and blocks the save (showing `error`) when `ok` is false.

### Provider presets & model options (`ai/profiles.py`)

`PROVIDER_PRESETS` holds the per-provider env template (base URL, timeouts, per-tier model aliases). `PROVIDER_MODELS` holds the config UI's model dropdown per provider — each option is `{id, label, context?, vision?}`; the first entry is the default and must equal the preset's `ANTHROPIC_MODEL` (pinned by a test). `get_provider_presets()` merges the two for the UI. Both are convenience shortlists (the UI also offers free-text "Custom"), and every choice is endpoint-validated on save, so a stale entry is caught rather than silently breaking a run.

Profile env keys ending in `_API_KEY`, `_AUTH_TOKEN`, `_ACCESS_TOKEN`, `_SECRET`, or `_PASSWORD` are Fernet-encrypted before `profiles.json` is written. The key is derived from the installation's owner-only `JWT_SECRET`; `profiles.json` itself is forced to mode `0600`. `ProfileManager.load()` decrypts only into server memory and automatically migrates legacy plaintext secret values on first load. Non-secret routing/model values remain readable for diagnostics.

A preset may also carry `group` + `variant`: presets sharing a `group` (e.g. `Alibaba Cloud` → Pay-as-you-go China/International, Coding Plan, Token Plan; `GLM` → China/International) collapse into one top-level button in the picker that reveals a variant sub-row, instead of cluttering the flat list.

`vision` is **verified, not casually web-sourced**. Where an account key exists it is **live-probed**: each id is sent small red and blue images and must identify both. Results: `qwen3.7-plus` / `qwen3.6-flash` / the Qwen-VL series read images → vision; `qwen3.x-max` (400s on images), DeepSeek (returns empty), and MiniMax (replies "I cannot see images" / wrong color) → text-only. **Kimi** `kimi-k3` is available from the Open Platform key and its OpenAI endpoint accepts multimodal message blocks through the adapter; **GLM** `glm-5.2/4.7/4.5-air` remains text-only (vision is the separate `glm-4.5v`/`glm-4v` line). `context` is doc-sourced because a full 1M-window probe is impractical.

### Kimi Open Platform adapter

- `routers/kimi_openai.py` exposes only `/api/kimi-openai/v1/messages` and rejects non-loopback clients. The Moonshot key is accepted from Claude Code's `x-api-key` header and forwarded only as `Authorization: Bearer`; it is never logged.
- `ai/openai_anthropic_adapter.py` converts Anthropic system/message/image/tool blocks to OpenAI Chat Completions, and converts normal or SSE responses back to Anthropic message events.
- Kimi K3's fixed sampling policy is respected by dropping Claude-specific temperature/top-p knobs. Anthropic `tool_choice=any` maps to `auto`, because Kimi Open Platform does not support OpenAI `required`.
- Existing profiles pointing at the retired Kimi Code preset are migrated once to the loopback base URL, `kimi-k3`, and `ANTHROPIC_API_KEY`; their secret remains encrypted at rest.

### Test surface

- `tests/unit/test_profile_validation.py` — the full verdict matrix via `httpx.MockTransport` (success/auth/not-found/stale-model/unreachable/wrong-protocol/non-JSON/missing-key/missing-model, trailing-slash join, header mapping).
- `tests/workflow/test_wf_profiles.py` — the `/validate` endpoint contract (200, no persistence) and the model-options contract.
- `tests/ai/test_profile_validation_live.py` — `ai`-marked, against real vendor endpoints using CI's `{PROVIDER}_API_KEY` secrets: good key/model → ok, bad model → rejected or reports-a-different-model, bad key → rejected (each provider self-skips without a key).

## Plugin Framework

`app/plugins.py` is the inversion-of-control seam: **core knows no
customer.** Instead of importing customer gates/guards/backends, core
reads them from an `ExtensionContext` that plugins populate at startup.
Removing a customer = not installing its wheel — zero core edits,
nothing to re-leak. This is PR-1 of the public-OSS / private-plugin split
(design-of-record: `plugin_design_v2.md`).

### Contract

| Symbol | Purpose |
|---|---|
| `Plugin` (ABC) | A plugin subclasses this and implements `install(ctx)`. Optional `load_contexts`, `name`, `version`. |
| `ExtensionContext` | What `install` writes to. `register_gate`, `register_pretool_gate`, `register_browser_backend`, `register_skill_source`, `register_prompt_fragment`, `register_service`, `register_router`, `register_frontend_bundle`. |
| `load_plugins(ctx)` | Loads the builtin (direct import, **fail-closed** — a missing builtin aborts startup) then external plugins (logged-and-skipped on failure — **fail-open** so one bad wheel can't take the server down). |
| `get_extension_context()` | Process-wide singleton; loads plugins once, lazily (so app-less unit tests that hit the gate path still see a populated registry). |
| `registered_gates()` / `registered_pretool_gates()` / `registered_browser_backends()` / `registered_skill_sources()` | Convenience accessors core call sites read. |

Registration is **declarative** — `install` only records into `ctx`; it
never touches the live FastAPI app. App-level effects are applied
separately: `main._wire_plugins` mounts plugin routers / frontend-bundle
routes at module load; the lifespan starts/stops background services.

### Discovery & isolation

Per-customer isolation is at **pack/install** time: each customer's
deployment installs only that customer's plugin wheels, so other
customers' code is absent on the box. The on-box loader then just loads
whatever is installed:

- the OSS **builtin** (`app/builtin_plugin.py:BuiltinPlugin`) by direct
  import — always present, no entry point / reinstall needed;
- external plugins via the `vibe_seller.plugins` entry-point group
  their wheels declare (sorted by name; deterministic order).

### What it replaced

`stop_gates.get_registered_gates`, `bash_safety.first_bash_deny`, and
`BrowserManager._get_backend` previously hardcoded their lists (and
imported customer gates / a money-transfer guard / browser-backend
classes directly). They now read from the registry. The `BuiltinPlugin`
registers only core's own, customer-agnostic contributions; customer
gates/guards/skills arrive via externally-installed plugin wheels.

Test surface: `tests/unit/test_plugins.py`.

## Turn Lifecycle (process-per-turn model)

A **turn is one CLI process**, and the turn ends when the process
exits. The `claude` CLI never exits on its own while stdin is open
(spike-verified), so **closing stdin is the turn terminator** — owned
by the quiescence watchdog in `ai/claude_backend_turns.py`
(`_TurnLifecycleMixin`, ticked from the stream's readline-timeout
branch).

**When stdin may close (soft linger)** — ALL of:
- an accepted result exists for the current turn (`_turn_result_seen`),
- the review/exec gates pass (same composite + fail-open budget as the
  result branch),
- no tracked async work is pending — **async subagents (Agent tool) OR
  background shell commands** (Bash/PowerShell auto-backgrounded past the
  blocking budget or `run_in_background`). Both register in `_async_agents`
  (`ai/claude_backend_subagents.py::_track_async_agents`): subagents on
  their "Async agent launched" ack, shells on their "…background… with
  ID: <id>" ack, each cleared on its `<task-notification>` completion. So
  a turn does not end while a `find`/export it launched is still running,
  and that command finishes + is incorporated instead of being orphaned,
- no AskUserQuestion is parked and not in the planning phase,
- the stream has been idle for the tier window.

**Never** while a question is pending or plan approval is parked.

**A process hosts many turns** (gate redrives, `<task-notification>`
continuations, injected follow-ups): every accepted execute-phase
result event is a turn boundary that emits its own `role='result'`
card, and the LAST non-empty one is the deliverable (`task.result`;
an explicit `set_task_result` still wins). `_last_result_is_error` is
per-result and folded into `_is_error_result` at process exit, so a
turn that recovered from an intermediate error ships COMPLETED while
forced errors (circuit breaker, rc≠0) stay FAILED.

**Backstops** (both strictly tighter than the pre-migration design):
- hard idle — total stream silence for `VIBE_TURN_HARD_IDLE_S` closes
  regardless of gate/async holds (a live *subagent* streams events
  through the parent, so silence that long means the work is dead);
- post-close kill escalation — a process still alive ~120s after any
  close is `_force_kill()`ed and its stall-reaper heartbeat stops
  (bounds the GLM stall-after-result wedge).

**Runaway background command backstop.** The hard-idle "silence = dead"
premise holds for subagents (they stream) but NOT for background shell
commands (a `sleep`/`find` emits nothing to the stream, so its liveness
is invisible). A background command that never completes is therefore
force-closed by hard idle *while still running* and killed with no
completion record. Resuming that session on the next follow-up would
make the CLI inject a reconciliation `<task-notification>` that collides
with the follow-up and aborts the turn's tool calls (`CANCEL_MESSAGE`) —
a confirm-gated `generate_image` then dies before its gate. So a
follow-up starts a **fresh session** (compacted history, not `--resume`)
when the prior session has an orphaned background task
(`workspace/manager.py::session_has_orphaned_bg_task`, wired in
`routers/tasks_conversation.py::send_task_message`). Two layers: the
turn-level wait prevents orphans for commands that finish; this contains
the orphan a genuine runaway still leaves.

**Follow-up delivery**: `send_user_message` returns a delivery bool
and opens a new turn; on a missed write (the message raced the turn
terminator) the conversation router falls through to the
resume/fresh-session spawn, so the message is re-routed, never
silently dropped.

| Variable | Default | Description |
|----------|---------|-------------|
| `VIBE_TURN_LINGER_S` | `60` | Soft-linger window (s) when async work (subagents or background shell commands) was launched this process. `0` = close at the result event (legacy behavior) |
| `VIBE_TURN_LINGER_QUIET_S` | `5` | Soft-linger window (s) for processes with no async work |
| `VIBE_TURN_HARD_IDLE_S` | `600` | Close after this much total stream silence regardless of holds. `0` = disabled |

Browser lifecycle (see docs/browser.md § Browser Lifecycle):

| Variable | Default | Description |
|----------|---------|-------------|
| `VIBE_BROWSER_IDLE_S` | `300` | Idle window before a browser with no live task is terminated. `0` = never |
| `VIBE_TAB_CAP` | `12` | Max tabs one task may keep open; oldest closed beyond it. `0` = unbounded |
| `VIBE_BROWSER_RELAUNCH_MAX` | `3` | Dead-mux full-env relaunches allowed per store per window before `start_session` refuses. `0` = unbounded |
| `VIBE_BROWSER_RELAUNCH_WINDOW_S` | `600` | Sliding window for the relaunch budget above. `0` = unbounded |
| `VIBE_BROWSER_START_TIMEOUT_S` | `180` | Ceiling on one store's `backend.start()`. It runs under a global lock, so an unbounded per-store retry loop starves every other store. `0` = unbounded |

Logging (`app/logging_setup.py`) — the backend log rolls on size **or**
age, whichever comes first, keeping `LOG_BACKUP_COUNT` numbered backups
(`backend_<port>.log.1`, …). On-disk ceiling is
`LOG_MAX_BYTES × (LOG_BACKUP_COUNT + 1)`; defaults give 10 GiB / 2 weeks.
`--dev` (`LOG_LEVEL=DEBUG`) is what makes this matter — DEBUG chatter from
`aiosqlite`/`httpcore`/`websockets` once grew an unrotated log to 5 GB.
`start.sh` applies the same policy to `backend.log` (uvicorn's
stdout/stderr, captured by a shell redirect the handler can't reach).

| Variable | Default | Description |
|----------|---------|-------------|
| `LOG_LEVEL` | `INFO` | `--dev` sets `DEBUG` |
| `LOG_MAX_BYTES` | `5368709120` (5 GiB) | Roll when the log would exceed this. `0` = no size trigger |
| `LOG_ROTATE_DAYS` | `7` | Roll when the log is this old. `0` = no age trigger |
| `LOG_BACKUP_COUNT` | `1` | Old logs kept; the oldest is deleted as backups shift down. `0` = keep none |

Setting both `LOG_MAX_BYTES=0` and `LOG_ROTATE_DAYS=0` disables rotation
(plain unbounded `FileHandler`).

## Configuration

All config in `config.py`. Key settings:

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `sqlite+aiosqlite:///$HOME/.vibe-seller/data/vibe_seller.db` | Database connection (computed at runtime via `Path.home()`, not settable via env) |
| `SECRET_KEY` | Auto-generated | JWT signing key (env: `SECRET_KEY`) |
| `LOG_LEVEL` | `INFO` | Python logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). Use `./start.sh --dev` to set `DEBUG` + `AGENT_DEBUG=1` |

## Database

SQLite with async access via `aiosqlite`. Tables auto-created on startup via `Base.metadata.create_all`. No Alembic migrations — schema managed directly by SQLAlchemy model definitions.

Auth: JWT httpOnly cookie (7-day expiry). Login is **optional** (default off). When `auth_required` is `false` (DB setting), all endpoints return the default admin user without authentication. When enabled, JWT validation applies as usual. The `auth_required` setting is seeded from `VIBE_AUTH_REQUIRED` env var on first boot only — once toggled in the UI, the env var is ignored. Admin credentials (`ADMIN_EMAIL`/`ADMIN_PASSWORD`) are also first-boot-only; once changed in the UI, env vars are ignored unless `FORCE_ADMIN_RESET=true` is set.

Database file: `~/.vibe-seller/data/vibe_seller.db`. Delete to reset.

### Conventions

- All PKs are UUIDs generated via `uuid.uuid4()`, stored as TEXT
- Timestamps are ISO 8601 strings stored as TEXT
- JSON data stored as TEXT columns — serialized with `json.dumps()`, deserialized with `json.loads()`
- All models registered via `app/models/__init__.py` to ensure table creation on startup
