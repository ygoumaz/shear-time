# Design Document

## Overview

This design describes how to migrate the Coiffeuse application from its current split deployment (Flask backend on Render, React/CRA frontend on Vercel, PostgreSQL on Render) to a unified deployment on fly.io, without a big-bang cutover.

The approach mirrors the phased structure already used in `migration-render-to-railway.md`: build the new deployment on an isolated branch, provision new infrastructure, reproduce production data into it, validate it end-to-end, and only then redirect traffic — keeping the old deployment suspended (not deleted) for a 14-day rollback window.

Two fly.io Apps are introduced:

- **`coiffeuse-backend`** — runs the existing Flask API (`backend/`) as a Fly Machine, built from a Dockerfile, with an `[deploy.release_command]` step that runs Alembic migrations before any Machine starts serving traffic, and a Fly Volume mounted at `/data` holding the Fly_Database's SQLite file.
- **`coiffeuse-frontend`** — serves the CRA production build (`frontend/build`) as a Fly Machine running a small static file server with SPA fallback routing, built from a Dockerfile, with `REACT_APP_API_URL` baked in at build time.

Both are created and configured exclusively on `migration-fly-io` (the Migration_Branch), so Render's and Vercel's git-integration auto-deploy hooks — which watch `main` — are unaffected until the branch is merged.

Before Cutover, deploys to both Apps are triggered manually via `flyctl deploy` from `migration-fly-io`, exactly as described in the Backend and Frontend component sections below — this manual, branch-scoped process is unchanged by this design and remains how the Migration_Engineer iterates on the fly.io deployment while validating it. A new **`Fly_Deploy_Workflow`** (a GitHub Actions workflow, added on `migration-fly-io` per Requirement 10) is introduced as the deployment mechanism used *after* Cutover: once `migration-fly-io` is merged into the production branch, subsequent commits to the production branch deploy to both Apps automatically, replacing the need for further manual `flyctl deploy` invocations (Requirement 8 Acceptance Criterion 7).

A companion `Cost_Report`, produced using fly.io's published Pay-As-You-Go pricing (retrieved at design time, see Cost Analysis Methodology below), gates whether Cutover is permitted at all, per Requirement 1 and Requirement 7 Acceptance Criterion 3.

## Architecture

### Topology

```mermaid
flowchart TB
    subgraph Users
        Browser[Browser]
    end

    subgraph "fly.io - region: cdg (or chosen primary region)"
        FE[Fly App: coiffeuse-frontend<br/>Machine: static file server<br/>serves CRA build + SPA fallback]
        subgraph "Fly App: coiffeuse-backend"
            BE[Machine: gunicorn + Flask<br/>release_command: flask db upgrade]
            VOL[(Fly Volume: /data<br/>SQLite file: app.db)]
            BE -- "reads/writes /data/app.db" --> VOL
        end
        FE -- "REACT_APP_API_URL (build-time)" --> BE
    end

    subgraph "Existing (kept warm during migration, suspended after Cutover)"
        Render[Render: Flask API]
        Vercel[Vercel: CRA static site]
        RenderDB[(Render PostgreSQL)]
        Render --> RenderDB
    end

    Browser -- "pre-Cutover: production traffic" --> Vercel
    Vercel --> Render
    Browser -- "pre-Cutover: validation traffic only" --> FE
    Browser -- "post-Cutover: production traffic" --> FE
```

### Branch and CI/CD isolation

Render and Vercel are both configured (per their dashboards, external to this repo) to auto-build/deploy from the branch currently in production — referred to as the **production branch** below. This design does not change that configuration:

- All fly.io artifacts (`backend/fly.toml`, `backend/Dockerfile`, `frontend/fly.toml`, `frontend/Dockerfile`, `frontend/docker/`, migration scripts) are added exclusively on `migration-fly-io`.
- Nothing on `migration-fly-io` alters `backend/config.py`'s existing `DATABASE_URL` fallback behavior or removes any file Render/Vercel depend on (e.g., no `render.yaml`/`vercel.json` exist today, so there is nothing to preserve there — but `Procfile`-equivalent behavior, i.e. how Render currently starts the process, must not be touched).
- Before Cutover, deploys to `coiffeuse-backend` / `coiffeuse-frontend` are triggered manually via `flyctl deploy` from `migration-fly-io` — never from the production branch's CI.
- The `Fly_Deploy_Workflow` file (`.github/workflows/deploy-fly.yml`, see Component 4 below) is itself added exclusively on `migration-fly-io` (Requirement 10 Acceptance Criterion 1), same as every other fly.io artifact listed above. Its `on.push.branches` filter is scoped to the **production branch** (`main`), not to `migration-fly-io` — so, until the branch is merged, the workflow file exists in the repository's history on `migration-fly-io` but never actually runs, because GitHub Actions only evaluates a workflow file's triggers using the version of that file present on the branch/commit being pushed, and no commits are pushed to `main` from this migration until Cutover. This mirrors the same branch-isolation reasoning as the rest of this section: the workflow is inert with respect to `migration-fly-io` pushes by construction (Requirement 10 Acceptance Criterion 2), and only becomes live once merged into `main` as part of Cutover (Requirement 8 Acceptance Criterion 7).
- Because Render and Vercel only watch the production branch, commits to `migration-fly-io` never trigger a Render or Vercel build (Requirement 2 Acceptance Criterion 2). This is a property of Render/Vercel's existing branch-watching configuration, not something this repo's code controls, so it is verified once as an integration check rather than continuously tested.
- If a commit on `migration-fly-io` accidentally touches a file Render/Vercel rely on, `git diff main...migration-fly-io -- <path>` against the known Render/Vercel file set catches it before merge (Requirement 2 Acceptance Criterion 3/4).

## Components and Interfaces

### 1. Backend: `coiffeuse-backend`

**Dockerfile** (`backend/Dockerfile`, new — Render currently builds this with buildpacks, not a Dockerfile):

```dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8080
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "app:create_app()"]
```

**`backend/fly.toml`** (new):

```toml
app = "coiffeuse-backend"
primary_region = "cdg"

[build]

[deploy]
  release_command = "flask db upgrade"

[env]
  FLASK_DEBUG = "False"
  PORT = "8080"

[http_service]
  internal_port = 8080
  force_https = true
  auto_stop_machines = false
  auto_start_machines = true
  min_machines_running = 1

[[vm]]
  cpu_kind = "shared"
  cpus = 1
  memory_mb = 256

[[mounts]]
  source = "coiffeuse_data"
  destination = "/data"

[checks]
  [checks.health]
    type = "http"
    path = "/"
    interval = "15s"
    timeout = "5s"
```

`release_command` runs `flask db upgrade` as a one-off Machine, once, before the deploy proceeds to replace running Machines — this is fly.io's built-in mechanism for satisfying Requirement 3 Acceptance Criteria 3 and 4: if the release command exits non-zero, flyctl aborts the deploy, no new Machine starts serving, and the failure (including the Alembic error) is surfaced in `flyctl deploy` output and `flyctl logs`.

The `[[mounts]]` block attaches the Fly Volume (created once via `flyctl volumes create coiffeuse_data --region cdg --size 1`) at `/data` on every Machine belonging to `coiffeuse-backend`, so the SQLite file at `/data/app.db` persists across restarts and redeploys (Requirement 5 Acceptance Criterion 3). Because a release-command Machine and the app's serving Machine are separate Machine instances that both need the same volume, and a Fly Volume can only be attached to one Machine at a time, `release_command` runs its migration against the same mounted path — fly.io schedules the release-command Machine in the same volume-having configuration before rotating in the new serving Machine.

**Required environment variables / secrets** (set via `flyctl secrets set`, not committed):

| Name | Purpose | Required |
|---|---|---|
| `DATABASE_URL` | File-path based SQLite connection string pointing at the mounted Fly Volume, e.g. `sqlite:////data/app.db`, consumed by the existing `Config.SQLALCHEMY_DATABASE_URI` | yes |
| `CORS_ALLOWED_ORIGINS` | Comma-separated allow-list of origins (new — see CORS below) | yes |

Startup validation (new, added to `create_app()`): before `db.init_app`, check that `DATABASE_URL` and `CORS_ALLOWED_ORIGINS` are set and non-empty; if not, raise `RuntimeError(f"Missing required environment variable: {name}")` so the process exits non-zero and the Machine never reaches a healthy state (Requirement 3 Acceptance Criterion 6). This reuses the same fail-fast shape as the migration failure case.

**CORS allow-list** (replaces the current permissive `CORS(app)` in `app.py`):

```python
allowed_origins = [o.strip() for o in os.environ["CORS_ALLOWED_ORIGINS"].split(",")]
CORS(app, origins=allowed_origins)
```

Until Cutover, `CORS_ALLOWED_ORIGINS` is set to the Fly_Frontend_Deployment domain (`https://coiffeuse-frontend.fly.dev`, or its custom domain) plus the existing Vercel_Deployment domain(s) (`https://<project>.vercel.app` and any Vercel preview wildcard already in use), satisfying Requirement 3 Acceptance Criterion 5. After Cutover this list is trimmed to the fly.io frontend domain only, as part of the cutover steps (Requirement 8).

**API surface**: unchanged. `routes.py` is deployed as-is; no endpoint, method, or response shape changes, so Fly_Backend_Deployment is endpoint-for-endpoint equivalent to Render_Deployment by construction (Requirement 3 Acceptance Criterion 1).

### 2. Frontend: `coiffeuse-frontend`

CRA's `react-scripts build` embeds `REACT_APP_API_URL` at build time (already CRA's documented behavior — no new mechanism needed), so the Dockerfile takes it as a build argument:

**Dockerfile** (`frontend/Dockerfile`, new):

```dockerfile
FROM node:20-slim AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
ARG REACT_APP_API_URL
ENV REACT_APP_API_URL=${REACT_APP_API_URL}
RUN node scripts/validate-api-url.js && npm run build

FROM node:20-slim
WORKDIR /app
RUN npm install -g serve
COPY --from=build /app/build ./build
EXPOSE 3000
CMD ["serve", "-s", "build", "-l", "3000"]
```

`serve -s` (single-page-app mode) rewrites any unmatched path to `index.html` with a 200, which is the same SPA-fallback behavior Vercel already provides for `react-router-dom` client-side routes (Requirement 4 Acceptance Criterion 3) — Vercel's default CRA preset does this via an implicit rewrite-all-to-`/index.html` rule, and `serve -s` replicates it directly.

`scripts/validate-api-url.js` (new, small Node script) fails the build with a message naming `REACT_APP_API_URL` if the variable is missing or is not a syntactically valid absolute URL (checked via `new URL(value)`), satisfying Requirement 4 Acceptance Criterion 4.

**`frontend/fly.toml`** (new):

```toml
app = "coiffeuse-frontend"
primary_region = "cdg"

[build]
  [build.args]
    REACT_APP_API_URL = "https://coiffeuse-backend.fly.dev"

[http_service]
  internal_port = 3000
  force_https = true
  auto_stop_machines = false
  auto_start_machines = true
  min_machines_running = 1

[[vm]]
  cpu_kind = "shared"
  cpus = 1
  memory_mb = 256
```

### 3. Database: Fly_Database (SQLite on a Fly Volume)

There is no separate database App. The Fly_Database is a single SQLite file, `app.db`, stored on the same Fly Volume mounted into `coiffeuse-backend` at `/data` (created via `flyctl volumes create coiffeuse_data --region cdg --size 1`, sized per the Cost Analysis Methodology below). `DATABASE_URL` is set to `sqlite:////data/app.db` (four slashes: the `sqlite://` scheme followed by the absolute path `/data/app.db`), which flows unchanged into `backend/config.py`'s existing `SQLALCHEMY_DATABASE_URI = os.getenv('DATABASE_URL', 'sqlite:///barber.db')` fallback pattern (Requirement 5 Acceptance Criterion 2) — this already matches the local-dev SQLite fallback shape, just pointed at the mounted volume path instead of a relative path.

**Startup file-access check** (new, added to `create_app()` alongside the existing environment-variable validation): before `db.init_app`, verify that the directory containing the SQLite file (`/data`) exists and is writable, using `os.access(os.path.dirname(db_path), os.W_OK)` (or attempting to open the file in append mode and catching `OSError`/`PermissionError`). If the check fails — volume not mounted, directory missing, or file not writable — raise `RuntimeError("Fly_Database file is not accessible: <path>")`, so the process exits non-zero and the Machine never reaches a healthy state, satisfying Requirement 5 Acceptance Criterion 4. This reuses the same fail-fast shape as the missing-environment-variable case in the Backend component above, rather than relying on the first SQLAlchemy call to surface an `OperationalError`.

**`backend/config.py`'s `SQLALCHEMY_ENGINE_OPTIONS`** (`pool_pre_ping`, `pool_recycle`, `pool_size`, `max_overflow`) no longer applies: those options exist to manage a pool of network connections to a server process, which is a PostgreSQL/network-database concept that has no equivalent for a SQLite file opened in-process. This design removes `SQLALCHEMY_ENGINE_OPTIONS` from `Config` entirely for the SQLite connection. In its place:

- **WAL mode**: SQLite's default `DELETE` journal mode holds a lock on the whole database file for the duration of a write; `PRAGMA journal_mode=WAL` (set once, either via a migration or on each connection via SQLAlchemy's `PRAGMA` event listener) allows readers to keep working during a write and reduces `database is locked` errors under the app's normal read-heavy, occasional-write traffic pattern. This is a one-line addition to `create_app()` (`db.session.execute(text("PRAGMA journal_mode=WAL"))` after `db.init_app`) rather than an engine-option change.
- **Single-writer constraint**: SQLite serializes writers at the file level — a second process attempting a concurrent write while another holds the write lock will block (or fail with `database is locked` once SQLite's busy-timeout is exceeded). Because a Fly Volume can only be attached to one Machine at a time, this is naturally enforced at the infrastructure level: `coiffeuse-backend` cannot run more than one Machine, so there is only ever one process writing to `/data/app.db`. See the constraint noted below.

**Constraint: `coiffeuse-backend` must not scale beyond one Machine.** `min_machines_running = 1` (already set in `backend/fly.toml`) combined with the fact that a Fly Volume attaches to exactly one Machine means `coiffeuse-backend` cannot be horizontally scaled — a second Machine could not mount the same volume simultaneously, and even if it could, SQLite does not support multiple concurrent writer processes. This is an explicit, accepted tradeoff of moving from a Postgres-backed database (which could support multiple backend Machines connecting over the network) to a file-based SQLite database: this application has never required horizontal scaling of the backend, so the tradeoff costs nothing in practice, but it must not be relaxed by adding a second Machine or a `[http_service.concurrency]`-driven autoscale-out configuration without re-provisioning a networked database first.

### 4. CI/CD: `Fly_Deploy_Workflow`

A single GitHub Actions workflow file, `.github/workflows/deploy-fly.yml`, deploys both `coiffeuse-backend` and `coiffeuse-frontend`. Like every other fly.io artifact in this design, it is added exclusively on `migration-fly-io` (Requirement 10 Acceptance Criterion 1; see Branch and CI/CD isolation above for why that placement keeps it inert until Cutover).

**Trigger scope** (Requirement 10 Acceptance Criterion 2): the workflow's `on.push.branches` filter lists only the production branch (`main` — the same placeholder used elsewhere in this design for "the branch currently used by Render_Deployment and Vercel_Deployment"), and deliberately omits `migration-fly-io`. A push to `migration-fly-io` therefore never matches the trigger, regardless of what the workflow file itself contains at that commit.

**Deploy steps** (Requirement 10 Acceptance Criterion 3): two independent jobs, `deploy-backend` and `deploy-frontend`, so the two Apps deploy in parallel and a slow or stuck deploy of one does not block the other. Each job:
1. Checks out the repository (`actions/checkout@v4`).
2. Installs `flyctl` via `superfly/flyctl-actions/setup-flyctl@master` (matching the setup action already used in fly.io's own GitHub Actions examples).
3. Runs `flyctl deploy --remote-only -c <app>/fly.toml`, scoping the deploy to that App's own `fly.toml` via the `-c` flag so `deploy-backend` never touches `frontend/fly.toml` and vice versa.

**Authentication** (Requirement 10 Acceptance Criterion 4): both jobs read `FLY_API_TOKEN` from the job's `env`, sourced from the `secrets.FLY_API_TOKEN` GitHub Actions secret (configured once in the repository's Settings → Secrets, external to this repo, per the migration documentation update below). The token is never written into the workflow YAML or any other committed file — only the secret *reference* (`${{ secrets.FLY_API_TOKEN }}`) appears in source control.

**Failure handling** (Requirement 10 Acceptance Criterion 5): `flyctl deploy` exits non-zero on a failed deploy (e.g., a failing `release_command`, an image build failure, or a health-check timeout during rollout — the same failure modes already listed in the Error Handling section for the manual `flyctl deploy` path). Neither step sets `continue-on-error: true`, and no step in either job swallows the exit code, so GitHub Actions' default behavior applies: a non-zero exit fails that step, which fails the job, which fails the workflow run. No additional error-handling code is required to satisfy this criterion — it follows directly from not overriding GitHub Actions' default step-failure propagation.

```yaml
# .github/workflows/deploy-fly.yml
name: Deploy to Fly.io

on:
  push:
    branches:
      - main   # production branch — the branch currently used by Render_Deployment and Vercel_Deployment

jobs:
  deploy-backend:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: superfly/flyctl-actions/setup-flyctl@master
      - name: Deploy backend
        run: flyctl deploy --remote-only -c backend/fly.toml
        env:
          FLY_API_TOKEN: ${{ secrets.FLY_API_TOKEN }}

  deploy-frontend:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: superfly/flyctl-actions/setup-flyctl@master
      - name: Deploy frontend
        run: flyctl deploy --remote-only -c frontend/fly.toml
        env:
          FLY_API_TOKEN: ${{ secrets.FLY_API_TOKEN }}
```

`deploy-backend` and `deploy-frontend` have no `needs:` dependency between them, so GitHub Actions schedules them concurrently — a deploy of one App is never blocked waiting on the other, and a failure in one job (e.g., a backend migration failure) does not prevent the other job from running or being reported on its own merits, while the overall workflow run is still reported as failed if either job fails.

## Data Models

No changes to `backend/models.py` (`Customer`, `Appointment`) or to the Alembic migration history in `backend/migrations/versions/` — the same schema and the same migration chain are applied to the Fly_Database (via `flask db upgrade` against the SQLite file) as already exist for the Render database. This design introduces one new artifact class: a **data reproduction manifest**, used by the reproduction/verification tooling below.

```python
# Conceptual shape used by the verification script (Requirement 6)
TableRowCounts = dict[str, int]   # e.g. {"customer": 42, "appointment": 130, "alembic_version": 1}

class ReproductionResult:
    matched: bool
    mismatches: list[TableMismatch]   # empty when matched is True

class TableMismatch:
    table_name: str
    expected_count: int   # from Production_Database
    actual_count: int     # from Fly_Database
```

### Data reproduction procedure

Since Production_Database is PostgreSQL and Fly_Database is SQLite, a binary `pg_dump`/`pg_restore` flow cannot be used end-to-end — `pg_restore` only writes to a PostgreSQL server. Instead, the reproduction procedure is a small Python script (`scripts/reproduce_prod_data.py`, added on `migration-fly-io`) that reads rows from Production_Database over SQLAlchemy and writes them into the Fly_Database SQLite file using the same `backend/models.py` model classes (`Customer`, `Appointment`), so column types and constraints are handled by the ORM rather than by hand-translating PostgreSQL's wire/dump format into SQLite's. The script is re-runnable, so it is safe to re-run at any time before Cutover (Requirement 6 Acceptance Criterion 5):

1. Open a **read-only** connection to Production_Database (a dedicated read-only Postgres role, or a connection wrapped with the write-guard classifier from Property 5 below, which rejects any non-`SELECT` statement before it is sent) — this structurally satisfies Requirement 6 Acceptance Criteria 6 and 7 rather than relying on runtime detection of write attempts.
2. For each model class in `backend/models.py` (in foreign-key-safe order: `Customer` before `Appointment`), query all rows from Production_Database via that model's mapped table (`session_prod.query(Customer).all()`, etc.) and record `expected_counts[table_name] = len(rows)`.
3. Write to a **new, empty** SQLite file (e.g., `/data/app.db.new`) rather than the live `/data/app.db` — create the schema there via `db.create_all()` (or `flask db upgrade` pointed at the new file) bound to a separate SQLAlchemy engine, then bulk-insert the rows read in step 2 into that engine, preserving primary keys so foreign keys (`Appointment.customer_id`) remain valid.
4. Run the row-count verification function (`verify_row_counts(expected_counts, actual_counts) -> ReproductionResult`, the pure function covered by Property 3 below) against every table in both the new file and Production_Database.
5. If `ReproductionResult.matched` is `False`, print each `TableMismatch` (table name, expected, actual), delete the incomplete new file, and exit non-zero — the live `/data/app.db` is never touched during steps 2-4, so it remains unmodified until the procedure is re-run (Requirement 6 Acceptance Criterion 3).
6. If matched, perform the sampling check: for each table, fetch `min(10, row_count)` rows (ordered by primary key) from both the new file and Production_Database and diff them (Requirement 6 Acceptance Criterion 4).
7. Only once both checks pass, atomically replace `/data/app.db` with `/data/app.db.new` (a single `os.replace()` call, atomic on the same filesystem/volume) and restart `coiffeuse-backend` so it re-opens the replaced file.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

This design applies property-based testing to the pure calculation and decision logic introduced by this migration (cost arithmetic, row-count verification, CORS allow-list matching, URL validation, SQL write-guard classification, sample-size calculation) — not to the infrastructure provisioning itself, which is covered by integration/smoke checks in the Testing Strategy section below.

**Property reflection**: The prework identified candidate properties for 1.3 (savings calculation) and 1.7 (not-cost-justified flag). Both operate on the same two inputs (current cost, projected cost) and the flag in 1.7 is fully determined by the sign of the difference computed in 1.3, so they are combined into a single property (Property 1) covering the cost comparison calculator end to end. The two candidates for 6.2 and 6.3 (row-count match, and mismatch reporting) are likewise combined into a single property (Property 3), since a verification function that correctly reports mismatches for unequal counts and no mismatches for equal counts is one comprehensive behavior rather than two.

### Property 1: Cost comparison arithmetic is consistent with its inputs

For any non-negative current monthly cost and any non-negative projected monthly cost (both expressed in USD with 2 decimal places), the computed savings equals current cost minus projected cost exactly, and the "not cost-justified" flag is set if and only if the projected cost is strictly greater than the current cost.

**Validates: Requirements 1.3, 1.7**

### Property 2: Largest cost category is the true maximum

For any non-empty mapping from fly.io resource category (compute, persistent storage, bandwidth) to a non-negative USD cost, the category identified as contributing the largest share equals the category with the maximum value in that mapping, with ties broken deterministically (e.g., by category name) rather than arbitrarily.

**Validates: Requirements 1.5**

### Property 3: Row-count verification reports exactly the mismatched tables

For any two mappings from table name to row count (one representing Production_Database, one representing Fly_Database) covering the same set of table names, the verification function reports `matched = True` with an empty mismatch list if and only if every table's counts are equal, and otherwise reports `matched = False` with a mismatch list that contains exactly the tables whose counts differ, each annotated with its correct expected and actual counts.

**Validates: Requirements 6.2, 6.3**

### Property 4: Sample size never exceeds 10 or the table's row count

For any non-negative table row count, the sampling check's computed sample size equals the smaller of 10 and the row count (so a 0-row table samples 0 rows, and a table with 9, 10, or 1000 rows samples 9, 10, or 10 rows respectively).

**Validates: Requirements 6.4**

### Property 5: The read-only write-guard rejects all write statements and allows all read statements

For any SQL statement string classified as a data- or schema-modifying statement (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `CREATE`, and case/whitespace variations thereof), the write-guard used on the Production_Database connection rejects it before execution and aborts immediately; for any SQL statement string classified as a read-only statement (`SELECT`, `COPY ... TO`, `SHOW`, and case/whitespace variations thereof), the write-guard allows it to proceed.

**Validates: Requirements 6.7**

### Property 6: The CORS allow-list decision matches independent allow-list membership

For any configured list of allowed origins (exact domains and `https://*.vercel.app`-style wildcard subdomain patterns) and any request `Origin` header value, the application's CORS allow/deny decision for that origin equals the decision produced by an independent reference implementation of allow-list membership (exact match, or suffix match against the wildcard's base domain).

**Validates: Requirements 3.5**

### Property 7: The `REACT_APP_API_URL` build-time validator accepts only syntactically valid absolute URLs

For any string value, the build-time validator accepts it if and only if it parses as an absolute URL with an `http` or `https` scheme and a non-empty host; for every string it rejects, including missing/empty values, the validator's error output names `REACT_APP_API_URL`.

**Validates: Requirements 4.4**

## Error Handling

| Failure | Detection | Behavior |
|---|---|---|
| Missing `DATABASE_URL` or `CORS_ALLOWED_ORIGINS` at backend startup | Explicit check in `create_app()` before `db.init_app` | Raise `RuntimeError` naming the missing variable; process exits non-zero; Fly health check fails; Machine is not marked healthy and serves no traffic (Req. 3.6) |
| Alembic migration failure during `release_command` | `flask db upgrade` exits non-zero | flyctl aborts the deploy; previously running Machines (if any) keep serving the prior version; error surfaced in `flyctl deploy`/`flyctl logs` (Req. 3.3, 3.4) |
| Fly_Database file inaccessible at startup (volume not mounted, `/data` missing, or file not writable) | Explicit file-access check in `create_app()` before `db.init_app` | Raise `RuntimeError` naming the inaccessible path; process exits non-zero; Fly health check fails; Machine is not marked healthy and serves no traffic (Req. 5.4) |
| `REACT_APP_API_URL` missing/invalid at frontend build time | `scripts/validate-api-url.js` run before `react-scripts build` | Build step exits non-zero with a message naming `REACT_APP_API_URL`; Docker build fails; `flyctl deploy` aborts (Req. 4.4) |
| Row-count mismatch after data reproduction | `verify_row_counts` result has non-empty mismatches | Reproduction script prints each mismatched table with expected/actual counts, exits non-zero, deletes the incomplete new SQLite file, and does not replace the live `/data/app.db` (Req. 6.3) |
| Accidental write attempt against Production_Database during reproduction | Read-only role rejects the statement at the database level, and/or the write-guard classifier rejects it before sending | Statement is rejected; script aborts immediately; Production_Database is unmodified (Req. 6.6, 6.7) |
| Post-Cutover outage, data-integrity error, or performance degradation | Manual observation by Migration_Engineer against a defined threshold (documented in the migration plan) | Migration_Engineer reactivates the suspended Render_Deployment/Vercel_Deployment and reverts traffic (Req. 8.2); this step is a documented runbook action, not automated code |

## Testing Strategy

**Unit tests** cover specific examples and edge cases that are not well-suited to randomization:
- Startup validation raises with the correct variable name for each required environment variable, tested individually (Req. 3.6).
- `Config.SQLALCHEMY_DATABASE_URI` reflects `DATABASE_URL` when set (Req. 3.2, 5.1/5.2 config wiring).
- Startup file-access check raises a `RuntimeError` naming the path when `/data` does not exist, and when it exists but is not writable (e.g., read-only permissions in a test fixture) (Req. 5.4).
- Startup file-access check passes without raising when `/data` exists and is writable (Req. 5.4 negative case).
- Simulated migration failure (bad revision) causes non-zero exit and no requests served (Req. 3.4).

**Integration/smoke checks** (1-3 examples, not property-based, since they verify infrastructure wiring and third-party service behavior rather than our own transformation logic):
- Requesting a small representative set of endpoints against both Render_Deployment and Fly_Backend_Deployment returns matching status codes and response shapes (Req. 3.1).
- A fresh Fly Machine boot completes `flask db upgrade` (visible via the `alembic_version` table and `flyctl releases` output) before the health check passes (Req. 3.3).
- Requesting `/`, a client-side route (e.g., `/appointments`), and a nonexistent path against `coiffeuse-frontend` all return the built `index.html` (Req. 4.1, 4.3).
- A marker row written to `/data/app.db` on `coiffeuse-backend`, followed by a Fly Machine restart (`flyctl machine restart`), is still present afterward, confirming the SQLite file on the Fly Volume persists across restarts (Req. 5.3).
- A second Machine attempting to write to `/data/app.db` while the first holds the write lock either blocks briefly then succeeds (busy-timeout) or fails with a `database is locked` error that the app logs and returns as a 5xx response, rather than corrupting the file — used to document the single-writer constraint rather than as a scaling test (Req. 5.4 related, informs the single-Machine constraint above).
- Full run of the data reproduction procedure against a representative seeded Production_Database, followed by row-for-row comparison against the resulting SQLite file (Req. 6.1).
- End-to-end create/update/delete of one Customer and one Appointment through `coiffeuse-frontend` and `coiffeuse-backend`, confirming success responses and that subsequent reads reflect each change (Req. 7.1).
- Running the data reproduction procedure twice in succession, confirming both runs succeed and row counts still match (Req. 6.5).
- Static check that `.github/workflows/deploy-fly.yml`'s `on.push.branches` list contains the production branch name (`main`) and does not contain `migration-fly-io` (Req. 10.2) — a simple YAML-parse assertion, run as part of CI on `migration-fly-io` itself so a future edit to the trigger scope is caught before merge.
- A controlled trigger test: pushing a throwaway commit to a disposable test branch (not `migration-fly-io`, not `main`) confirms the workflow does not run for that push, and pushing a test commit to `main` in a sandboxed/forked copy of the repository confirms both `deploy-backend` and `deploy-frontend` jobs run and complete (Req. 10.2, 10.3) — performed once during task execution to confirm the trigger scope behaves as configured, not as a continuously-run test.
- A deliberately broken `fly.toml` (e.g., pointing `release_command` at a nonexistent script) run through `flyctl deploy` in the same way the workflow invokes it confirms the command exits non-zero, which is what causes the workflow step/job/run to fail (Req. 10.5).

**Property-based tests** cover the pure calculation/decision logic identified in the Correctness Properties section above. The properties in this design are implemented in Python using [Hypothesis](https://hypothesis.readthedocs.io/), which is already a natural fit for this codebase's existing Python/Flask backend (no new language introduced; property tests for the cost report and reproduction scripts live alongside them under `scripts/`). Each property test:

- Runs a minimum of 100 iterations (Hypothesis's default `max_examples=100`, left unmodified or set explicitly via `@settings(max_examples=100)`).
- Is tagged with a comment referencing its design property, in the format:
  `# Feature: fly-io-migration, Property N: <property title>`
- Implements exactly one property from the Correctness Properties section.

| Property | Test file (proposed) |
|---|---|
| 1: Cost comparison arithmetic | `scripts/test_cost_report.py` |
| 2: Largest cost category | `scripts/test_cost_report.py` |
| 3: Row-count verification | `scripts/test_reproduce_prod_data.py` |
| 4: Sample size bound | `scripts/test_reproduce_prod_data.py` |
| 5: Write-guard classification | `scripts/test_reproduce_prod_data.py` |
| 6: CORS allow-list decision | `backend/test_cors.py` |
| 7: `REACT_APP_API_URL` validation | `frontend/scripts/validate-api-url.test.js` (using [fast-check](https://fast-check.dev/) for JS-side property testing, matching the frontend's existing JS toolchain) |

## Cost Analysis Methodology

Requirement 1 requires a full `Cost_Report` with concrete dollar figures; producing that report with final numbers is a task-level deliverable (tracked in the implementation plan), not part of this design. This section fixes the **methodology** the report must follow, using fly.io's Pay-As-You-Go pricing retrieved from `fly.io/docs/about/pricing/` and `fly.io/docs/about/billing/` at design time:

- **Compute**: `coiffeuse-backend` and `coiffeuse-frontend` are each sized as a single `shared-cpu-1x` Machine at 256 MB ($1.94/month each if left running continuously, per the published started-Machine preset rate) — two Machines total, since there is no longer a separate database Machine. The Cost_Report must state whether Machines use `auto_stop_machines`/`auto_start_machines` (which would reduce this below the always-on rate) or run continuously (`min_machines_running = 1`, as drafted above), since fly.io bills started Machines per second.
- **Persistent storage**: a single Fly Volume attached to `coiffeuse-backend`, holding only the SQLite file (no separate Postgres data directory, WAL/replication files, or a second Machine's worth of storage), sized in the Backend component section above (1 GB — likely smaller than the previous 3 GB Postgres volume estimate, since a single-table-scale SQLite file for this app's data is well under 1 GB), billed at $0.15/GB/month.
- **Bandwidth**: outbound data transfer only (inbound is free); the Cost_Report must estimate expected monthly egress GB for this app's traffic pattern and apply the region-appropriate published per-GB rate (e.g., $0.02/GB for North America/Europe).
- **Other line items to include**: TLS certificates (first 10 single-hostname certs free, so $0/month expected here) and whether a dedicated IPv4 is provisioned ($2/month if so; the design above relies on the free shared anycast IPv4/IPv6).
- **Sizing assumptions to disclose** (Req. 1.4): vCPU count and type (1, shared) and memory (256 MB) per Machine for both Machines, volume size (1 GB, attached only to `coiffeuse-backend`), machine instance counts (1 each, and explicitly capped at 1 for `coiffeuse-backend` per the single-writer constraint above), and region (`cdg`, or whichever region is finalized before Cutover).
- **Largest category identification** (Req. 1.5): computed via Property 2 above once the three category totals are filled in.
- **Savings/justification determination** (Req. 1.3, 1.7): computed via Property 1 above, comparing the resulting fly.io total against the current documented $13.30/month Render+Vercel cost.
- **Pricing retrieval date** (Req. 1.6): the Cost_Report must record the date the above fly.io docs pages were last consulted, since fly.io's published rates are subject to change.

## Notes on Migration Documentation (Requirement 9)

The full `migration-plan.md` (or similarly named document, mirroring `migration-render-to-railway.md`'s structure) is a documentation deliverable produced during task execution, not part of this design document. It must include, per Requirement 9: numbered provisioning steps for the two fly.io Apps described above (including creating and attaching the Fly Volume that holds the Fly_Database to `coiffeuse-backend`'s Machine), numbered data export/import/verification steps for the procedure described in Data Models, the full completed Cost_Report following the methodology above, the Cutover and rollback steps (including the 14-day retention period, the merge of `migration-fly-io` into the production branch, and the configuration of the `FLY_API_TOKEN` GitHub Actions secret described in Component 4 above), and the pre-Cutover validation checklist from Requirement 7 Acceptance Criterion 1.

Per the updated Requirement 9 Acceptance Criterion 4, the Cutover steps must explicitly enumerate, as their own numbered steps: (a) generating a fly.io API token (`flyctl tokens create deploy -x 999999h` or equivalent) and adding it to the repository's GitHub Actions secrets as `FLY_API_TOKEN` *before* merging, so the `Fly_Deploy_Workflow` can authenticate the moment it first runs on the production branch; and (b) the merge of `migration-fly-io` into the production branch itself, called out as the step that both completes Cutover's branch history and activates the `Fly_Deploy_Workflow`'s trigger for all subsequent commits (Requirement 8 Acceptance Criterion 7).
