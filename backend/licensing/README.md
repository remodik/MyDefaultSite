# Licensing subsystem (server + admin panel)

Backend for distributing licensed Python projects to client bots, plus the
admin panel. Client library: [`../../licensed_loader/`](../../licensed_loader/README.md).

Two modes (see the task priorities — **Mode A is the primary, fully-supported
path**; Mode B is an optional, deliberately-simple extension):

- **Mode A (`/api/v1/project/fetch`)** — returns an encrypted archive of the
  project's files; the client decrypts and runs them locally.
- **Mode B (`/api/v1/project/execute`)** — runs `entrypoint(**args)` on the
  server in an in-memory virtual package and returns the JSON result. Declare
  the remotely callable names in each module's `__exported__`, for example
  `__exported__ = ("calculate_reward",)` in `core.py` for the
  `core.calculate_reward` entrypoint. Exported functions must be public and
  defined in that module. Add these declarations to existing remote projects.

All tables use the `lic_` prefix (they do **not** touch the site's existing
`projects` / `files` / `licenses` tables).

## Layout

| File | Responsibility |
|---|---|
| `models.py` | SQLAlchemy models (`lic_*`). |
| `schemas.py` | Pydantic request/response models. |
| `crypto.py` | At-rest + transport encryption, key gen/hash (crypto is isolated here). |
| `service.py` | Shared queries: license resolution, effective-file computation, validity rules, logging. |
| `virtual_package.py` | In-memory `importlib` loader (natural package mount) for Mode B. |
| `executor.py` | Mode B worker process, resource limits and enforced timeout. |
| `runtime.py` | Mode B engine: cache, entrypoint resolution, timed execution. |
| `security.py` | Auto-suspend triggers (scrape / leaked key / failure bursts) + webhook alerts. |
| `client_routes.py` | Public endpoints (`/api/v1/project/*`) — the bot API. |
| `admin_routes.py` | Admin API (JWT admin auth) + serves the panel. |
| `portal_routes.py` | Client self-service portal (`/api/v1/licensing/portal/*`) + serves the portal page. |
| `deps.py` | Admin auth + client-portal auth dependencies. |
| `static/admin.html` | Self-contained admin panel (no build step). |
| `static/portal.html` | Self-contained client portal (no build step). |

## Setup

1. **Schema.** Run `uv run --locked alembic upgrade head` from the repository root before starting the API. Add an Alembic revision for changes to existing `lic_*` tables.

2. **Environment variables:**

   | Var | Required | Purpose |
   |---|---|---|
   | `LICENSING_MASTER_KEY` | **prod** | Key for at-rest encryption of file content. Falls back to `SECRET_KEY` in dev with a warning — **set it explicitly in production** (rotating it makes existing stored files undecryptable). |
   | `SECRET_KEY` | yes | Reused for admin JWT (same as the rest of the site). |
   | `LICENSING_ALERT_WEBHOOK` | no | Discord/Slack webhook; posted to on auto-suspend. |
   | `REDIS_URL` | multi-worker | Shared storage for SlowAPI and expiring license anomaly counters. Use the same Redis database on every worker. |
   | `LICENSING_EXEC_TIMEOUT` | no | Mode B per-call timeout, seconds (default 5). |
   | `LICENSING_RUNTIME_CACHE_TTL` | no | Mode B source cache TTL, seconds (default 300). |
   | `LICENSING_RATE_LIMIT_MAX` / `_WINDOW` | no | Hard per-key rate limit (default 60 / 60s). |
   | `LICENSING_SCRAPE_MAX` / `_WINDOW` | no | Auto-suspend on request floods (default 200 / 60s). |
   | `LICENSING_MULTI_FP_MAX` / `_WINDOW` | no | Auto-suspend on N fingerprints per key (default 2 / 300s). |
   | `LICENSING_FAILURE_MAX` / `_WINDOW` | no | Auto-suspend on failure bursts (default 12 / 120s). |

3. **Admin panel:** open `/licensing/admin`. Log in with a site account whose
   `role == "admin"`. Screens: Dashboard, Projects (file tree, drag-n-drop /
   folder upload, per-file enable, diff-before-save), Clients & Licenses
   (create license → one-time key, suspend/revoke/reactivate/unlocked, extend,
   per-client module toggles), Security events, Access logs (filters +
   pagination).

4. **Client portal:** send clients to `/licensing/portal`. They sign in with
   the **license key you gave them** — no accounts, no passwords. They see
   every project tied to them, its status, its price, and (once you've
   confirmed payment) can browse and download the sources.

   To manage a client's portal access, send an admin `PATCH` request to
   `/api/v1/licensing/admin/clients/{client_id}`. Set `"is_active": false`
   to block access or `"is_active": true` to restore it. Set
   `"revoke_portal_sessions": true` to require a new sign-in while leaving
   the client active. After upgrading to versioned sessions, existing
   portal users need to sign in again.

## Client portal & payment

The portal is the client-facing half of the panel. Payment is **manual and
out of band** — nothing here touches money or a payment gateway. "Paid" is
your assertion, made after *you* verified the funds arrived.

| Step | Who | Result |
|---|---|---|
| Set a price on a license (Licenses → Оплата) | you | `payment_status: unpaid`; the client sees the amount + your payment details |
| Pay, then press "Я оплатил" | client | `payment_status: pending` + webhook alert to you |
| Verify the money, press "Подтвердить оплату и выдать" | you | `payment_status: paid`, `status: unlocked` |
| Browse / download the sources | client | ZIP of the license's effective files |

Notes:

- **Confirming is a one-way door.** It sets `unlocked`, which is terminal —
  the server rejects any later attempt to suspend or revoke that license (see
  *License statuses*). Use "Отклонить заявку" if the money never showed up.
- Source downloads require a local license with status `unlocked`.
- **The portal respects module toggles**: a file disabled globally or for that
  license is absent from the listing *and* the ZIP, and can't be read by id.
- Pending claims surface on the admin dashboard, so the webhook is a
  convenience rather than the only channel. Set `LICENSING_ALERT_WEBHOOK` to
  get the ping.
- Portal sessions are JWTs marked `typ: lic_portal`, valid 7 days. They are
  rejected by the admin API, and site/admin tokens are rejected by the portal.
- Login is rate-limited per IP (10/min) and every attempt — including a wrong
  key — is written to `lic_access_logs` with `mode: portal`.

**Amounts are whole currency units** (`15000` = 15 000 ₽), matching the site's
existing `donations.amount` / `purchases.amount` convention.

## Typical workflow

1. **Create a project** and upload its `.py` files (paths preserved, e.g.
   `economy/core.py`). Re-uploading a path bumps its version.
2. **Create a client**, then **create a license** (client + project + plan + mode) →
   copy the key shown **once**.
3. Hand the client the key; they drop it into `licensed_loader`.
4. Manage over time: toggle individual modules per license, suspend/revoke
   instantly, review access logs, act on security events. Move a license to
   **`unlocked`** to end expiry checks. Hardware binding and the selected mode
   still apply.

Use `local` for `/fetch` and source downloads, or `remote` for `/execute`.
After upgrading to per-license modes, assign a mode to each existing license
in the admin panel or with `PATCH /api/v1/licensing/admin/licenses/{license_id}/mode`.
An existing license without a mode cannot fetch or execute code.

## License statuses

- `active` — normal.
- `suspended` — temporarily blocked (manual or auto). Reversible.
- `revoked` — blocked, treated as permanent (needs a new license to restore).
- `unlocked` — **delivered for good.** Ignores expiry. Fingerprint and mode
  checks still apply. Manual, final,
  audit-only. **Enforced as terminal**: once set, the API rejects any status
  change with 409, so a delivered license can never be quietly suspended or
  revoked. It enables source download in the client portal for local licenses.

Payment state (`payment_status`) is tracked *separately* from access status,
because money and access are different questions: `none` → `unpaid` →
`pending` → `paid`. A license can be `active` (the bot works) while still
`unpaid` (a trial), and `paid` is what justifies going `unlocked`.

## Security notes & limitations

- **Mode B runs trusted owner code.** A site administrator can upload and
  replace Python sources and choose which licenses allow remote execution. A
  license holder supplies arguments to exported functions. Treat Python
  sources and dependencies as part of the backend's trusted code.
- The worker receives a temporary directory, the Windows system directory when
  required, and standard input/output descriptors. On Linux it also receives
  CPU, address-space, file-size, and descriptor limits, and core dumps are
  disabled. The API terminates the POSIX process group and reaps its direct
  worker at completion, timeout, or cancellation. On Windows only the direct
  worker is terminated.
- The worker runs as the API user, with that user's filesystem, network and
  process permissions. Processes that detach from its group fall outside the
  group cleanup. An external code contribution requires operator review before
  enabling Mode B. Supporting unreviewed sources requires a separate worker
  identity or container with private mounts and PID namespace, network denied
  by default, and process and resource quotas for the whole worker.
- **License keys** are stored as SHA-256 hash + last 4 chars only; the plaintext
  is shown once at creation. The client sends the key on each request, so the
  server can verify (hash compare) and derive the Mode A transport key without
  ever persisting the plaintext.
- **Anomaly detection uses Redis when configured.** Workers share sliding
  windows with automatic expiry. The memory backend expires idle windows and
  retains up to 4096 license keys per worker. The persisted license status
  enforces suspensions across workers in both configurations.
- This is IP protection, not DRM against a determined reverse-engineer with the
  machine — as the task states. The value is the instant kill switch and the
  audit trail.
