# Telemetry

Telemetry is disabled by default and the repository contains no built-in
collector credentials or endpoint. A maintainer can explicitly configure a
self-managed PostHog project to receive anonymous, aggregate usage events.
**No business content is sent**:
no task titles, store/product names, error message text, screenshots,
chat content, AI profile names, email addresses, or credentials.
Identification is by an anonymous UUID
(`~/.vibe-seller/data/install_id`), never by user or email.

## Opt in

Configure both the backend and frontend at build/run time, then enable the
toggle in Settings:

- Backend: `VIBE_SELLER_TELEMETRY=1`, `VIBE_SELLER_POSTHOG_KEY`, and
  `VIBE_SELLER_POSTHOG_HOST`.
- Frontend build: `VITE_POSTHOG_PROJECT_KEY` and `VITE_POSTHOG_HOST`.

Without this explicit configuration, telemetry remains inactive and no
telemetry requests leave the machine.
