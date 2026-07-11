# Migration Plan: Render + Vercel → fly.io

## Overview

Migrate the Coiffeuse application from its current split deployment (Flask backend on Render, React/CRA frontend on Vercel, PostgreSQL on Render) to a unified deployment on fly.io. The current combined hosting cost is $13.30/month on Render (Vercel is currently free-tier).

This is deliberately **not** a big-bang cutover. Two new fly.io Apps are stood up alongside the existing Render/Vercel deployment on a dedicated migration branch, production data is reproduced into the new SQLite-backed database, the new deployment is validated end-to-end against that real data, and only then is traffic redirected. The old Render/Vercel deployments are suspended (not deleted) and retained for a **14-day rollback window** before decommissioning.

Two fly.io Apps are introduced:

- **`coiffeuse-backend`** — the existing Flask API (`backend/`), built from `backend/Dockerfile`, running on a Fly Machine. A `release_command` runs Alembic migrations before any Machine serves traffic, and a Fly Volume mounted at `/data` holds the SQLite database file.
- **`coiffeuse-frontend`** — the CRA production build (`frontend/build`), built from `frontend/Dockerfile`, served by a small static file server with SPA-fallback routing, with `REACT_APP_API_URL` baked in at build time.

All fly.io artifacts live exclusively on the migration branch, so Render's and Vercel's git-integration auto-deploy hooks (which watch the production branch, `main`) are unaffected until the branch is merged.

---

## Prerequisites

- `flyctl` installed and authenticated (`flyctl auth login`) — see https://fly.io/docs/flyctl/install/
- A fly.io account with a payment method on file (Pay-As-You-Go)
- Access to the Render dashboard to retrieve the Production_Database (PostgreSQL) **external connection string** and the Render backend env vars
- Python 3.11 available locally (to run `scripts/reproduce_prod_data.py`)
- The migration branch checked out. The design and task documents refer to this branch as **`migration-fly-io`**; the actual local branch in this repository is **`feature/migration-to-fly-io`**. Use whichever name matches your remote, but keep all fly.io work on this branch and never commit fly.io config to `main`.
- Confirm you are on the migration branch before provisioning:
  ```bash
  git branch --show-current   # expect: feature/migration-to-fly-io (a.k.a. migration-fly-io)
  ```

---

## Step 1: Provision the Fly Backend App (`coiffeuse-backend`)

1. From the repo root, create the backend App without deploying yet (the `backend/fly.toml` already declares `app = "coiffeuse-backend"`):
   ```bash
   flyctl apps create coiffeuse-backend
   ```
2. Confirm `backend/fly.toml` is present and contains the `[deploy] release_command = "flask db upgrade"`, the `[[mounts]]` block (`source = "coiffeuse_data"`, `destination = "/data"`), the `[http_service]` (internal port 8080), and the `[[vm]]` section (shared CPU, 1 vCPU, 256 MB). Do not edit these — they are the authoritative deployment config.

---

## Step 2: Create the Fly Volume for the Fly_Database

1. Create the persistent volume that will hold the SQLite database file. It must be in the **same region** as the backend App's `primary_region` (`cdg`):
   ```bash
   flyctl volumes create coiffeuse_data --region cdg --size 1 -a coiffeuse-backend
   ```
   This is a 1 GB volume named `coiffeuse_data`.
2. The volume attaches automatically to every `coiffeuse-backend` Machine via the `[[mounts]]` block in `backend/fly.toml`:
   ```toml
   [[mounts]]
     source = "coiffeuse_data"
     destination = "/data"
   ```
   The SQLite file therefore lives at `/data/app.db` and persists across restarts and redeploys.
3. **Single-Machine constraint:** a Fly Volume attaches to exactly one Machine at a time, and SQLite supports only one writer process. `coiffeuse-backend` must run exactly one Machine (`min_machines_running = 1`) and must **not** be scaled horizontally or given an autoscale-out config without first re-provisioning a networked database. This is an accepted tradeoff — the app has never needed backend horizontal scaling.

---

## Step 3: Provision the Fly Frontend App (`coiffeuse-frontend`)

1. Create the frontend App (the `frontend/fly.toml` already declares `app = "coiffeuse-frontend"`):
   ```bash
   flyctl apps create coiffeuse-frontend
   ```
2. Confirm `frontend/fly.toml` contains the `[build.args] REACT_APP_API_URL` value pointing at the backend (`https://coiffeuse-backend.fly.dev`), the `[http_service]` (internal port 3000), and the `[[vm]]` section. The frontend needs no volume.

---

## Step 4: Set backend secrets / environment variables

1. Set the required backend secrets. These are never committed — `flyctl secrets set` stores them encrypted on fly.io:
   ```bash
   flyctl secrets set \
     DATABASE_URL="sqlite:////data/app.db" \
     CORS_ALLOWED_ORIGINS="https://coiffeuse-frontend.fly.dev,https://<your-project>.vercel.app" \
     -a coiffeuse-backend
   ```
   - `DATABASE_URL` uses **four slashes**: the `sqlite://` scheme followed by the absolute path `/data/app.db` on the mounted volume. This flows into `backend/config.py`'s existing `SQLALCHEMY_DATABASE_URI` behavior.
   - `CORS_ALLOWED_ORIGINS` is a comma-separated allow-list. **Before Cutover** it must include both the Fly frontend domain **and** the existing Vercel domain(s) (plus any Vercel preview wildcard already in use), so validation traffic works from either origin. After Cutover it is trimmed to the fly.io frontend domain only.
2. If either variable is missing or empty at startup, the backend fails fast with `RuntimeError: Missing required environment variable: <name>` and the Machine never becomes healthy (by design).

---

## Step 5: Set the frontend build argument

1. The frontend consumes `REACT_APP_API_URL` at **build time** (CRA bakes it into the static bundle). It is supplied through the `[build.args]` block in `frontend/fly.toml`:
   ```toml
   [build]
     [build.args]
       REACT_APP_API_URL = "https://coiffeuse-backend.fly.dev"
   ```
2. If you need to override it for a one-off deploy, pass it explicitly:
   ```bash
   flyctl deploy -c frontend/fly.toml --build-arg REACT_APP_API_URL="https://coiffeuse-backend.fly.dev"
   ```
3. The build runs `scripts/validate-api-url.js` before `npm run build`; if `REACT_APP_API_URL` is missing or not a valid absolute URL, the build fails with an error naming `REACT_APP_API_URL`.

---

## Step 6: Deploy both Apps from the migration branch (manual, pre-Cutover)

Before Cutover, deploys are triggered **manually** from the migration branch (never from `main`'s CI):

1. Deploy the backend. The `release_command` (`flask db upgrade`) runs first as a one-off Machine against the mounted volume, applying all pending Alembic migrations before any serving Machine starts. If migrations fail, the deploy aborts and no new Machine serves traffic:
   ```bash
   flyctl deploy --remote-only -c backend/fly.toml
   ```
2. Deploy the frontend:
   ```bash
   flyctl deploy --remote-only -c frontend/fly.toml
   ```
3. Confirm both Apps are healthy:
   ```bash
   flyctl status -a coiffeuse-backend
   flyctl status -a coiffeuse-frontend
   flyctl logs -a coiffeuse-backend      # confirm migrations ran, no startup errors
   ```

---

## Step 7: Reproduce production data (export → import → row-count verification)

The Production_Database is PostgreSQL and the Fly_Database is SQLite, so a binary `pg_dump`/`pg_restore` flow cannot be used end to end. Instead, `scripts/reproduce_prod_data.py` reads every row from Production_Database over a **read-only guarded** connection and writes it into a new SQLite file using the `backend/models.py` ORM classes, then verifies the copy before swapping it in. The procedure is **re-runnable at any time before Cutover** to refresh the data.

1. Retrieve the Render Production_Database external connection string from the Render dashboard (its PostgreSQL instance → Connect / Info tab). Treat it as a secret; do not commit it.
2. Run the reproduction script, pointing it at Production_Database and at the live SQLite file path. Locally you can target a local file; on the Fly Machine the live path is `/data/app.db`:
   ```bash
   PROD_DATABASE_URL="postgresql://<render-connection-string>" \
   FLY_DATABASE_PATH="/data/app.db" \
   python scripts/reproduce_prod_data.py
   ```
   (Equivalently: `python scripts/reproduce_prod_data.py --prod-url "<...>" --live-db-path /data/app.db`.)
3. What the script does, in order:
   1. Opens a **read-only** connection to Production_Database. Every statement is passed through the write-guard classifier before it reaches the database, so any non-`SELECT` statement raises `WriteAttemptError` and the procedure aborts without touching production. The guard structurally guarantees the reproduction never modifies or deletes production data.
   2. Reads all `Customer` rows, then all `Appointment` rows (foreign-key-safe order), recording the expected row count per table.
   3. Writes the rows into a **new, empty** SQLite file (`<live_path>.new`) — never the live file — creating the schema via the ORM and preserving primary keys so `Appointment.customer_id` foreign keys stay valid.
   4. Counts the rows actually written and runs `verify_row_counts(expected, actual)` — the **row-count verification step** (Requirement 6 AC 2): the counts of every table in the Fly_Database must equal the counts in Production_Database.
   5. **On any row-count mismatch:** prints each mismatched table with its expected and actual counts to stderr, deletes the incomplete new file, and exits non-zero. The live `/data/app.db` is left untouched, so it remains in its pre-reproduction state until the script is re-run.
   6. **On a match:** runs a content-level sampling check comparing up to 10 rows per table (or all rows for tables with fewer than 10, including 0 for empty tables) field-by-field between the new file and Production_Database.
   7. Only once both checks pass, atomically `os.replace()`s the live file with the new file.
4. Verify success from the script output (`Reproduction succeeded: N row(s) copied (customer=…, appointment=…)`). You can independently spot-check counts on the backend Machine:
   ```bash
   flyctl ssh console -a coiffeuse-backend
   sqlite3 /data/app.db "SELECT count(*) FROM customer; SELECT count(*) FROM appointment;"
   ```
5. This step is safe to re-run right up until Cutover to pull a fresh copy of production data.

---

## Step 8: Cost Analysis

A detailed cost analysis (a full itemized `Cost_Report`) was **intentionally descoped** for this migration — it was judged overkill for a small single-app move. The high-level expectation is sufficient: the current Render cost is **$13.30/month** (per the requirements introduction, with Vercel on free tier), and fly.io on a small **shared-CPU Machine plus a 1 GB volume** is expected to be **comparable or lower**.

Because no formal `Cost_Report` is produced, the cutover gate defined in Requirement 7 Acceptance Criterion 3 (Cutover blocked unless a Cost_Report does not flag the migration as not cost-justified) is **not enforced by a formal report**. If cost is a concern, the Migration_Engineer should do a quick sanity check of fly.io's current published Pay-As-You-Go pricing (compute + volume + bandwidth for the sizing above) before Cutover to confirm the move is still cost-favorable.

---

## Step 9: Pre-Cutover validation checklist

Before redirecting any production traffic, confirm the fly.io deployment works end-to-end against the reproduced data. Perform the following CRUD checks through the **Fly frontend** (`https://coiffeuse-frontend.fly.dev`), confirming that reads through the **Fly backend** reflect each change, for **at least one Customer record and at least one Appointment record** (Requirement 7 AC 1):

**Customer:**
- [ ] **Create** a Customer through the Fly frontend → the create request returns a success response, and the record becomes retrievable through the Fly backend with field values matching the input.
- [ ] **Update** that Customer through the Fly frontend → the update returns a success response, and a subsequent read through the Fly backend reflects the updated field values.
- [ ] **Delete** that Customer through the Fly frontend → the delete returns a success response, and a subsequent read through the Fly backend confirms the record is no longer retrievable.

**Appointment:**
- [ ] **Create** an Appointment through the Fly frontend → success response, and the record is retrievable through the Fly backend with field values matching the input.
- [ ] **Update** that Appointment through the Fly frontend → success response, and a subsequent read through the Fly backend reflects the updated field values.
- [ ] **Delete** that Appointment through the Fly frontend → success response, and a subsequent read through the Fly backend confirms the record is no longer retrievable.

**Gating rule:** If **any** check above has been performed and failed, **do not perform Cutover** — regardless of whether Render/Vercel are currently serving traffic, and even if the failed check has not been re-attempted since it failed. Only proceed to Cutover once every check above passes.

---

## Step 10: Configure the `FLY_API_TOKEN` GitHub secret (before merge)

The post-Cutover deploy workflow (`.github/workflows/deploy-fly.yml`) authenticates to fly.io using `secrets.FLY_API_TOKEN`. This secret must be configured **before** the migration branch is merged, so the workflow works the moment it goes live on `main`:

1. Generate a deploy token:
   ```bash
   flyctl tokens create deploy -a coiffeuse-backend
   # and, if you scope tokens per-app, also:
   flyctl tokens create deploy -a coiffeuse-frontend
   ```
   (A single org-scoped deploy token that can access both Apps also works.)
2. In GitHub → the repository → **Settings → Secrets and variables → Actions → New repository secret**, add a secret named exactly `FLY_API_TOKEN` with the token value.
3. The token is never committed — only the reference `${{ secrets.FLY_API_TOKEN }}` appears in the workflow YAML.

---

## Step 11: Cutover — merge the migration branch into `main`

1. (Optional but recommended) Run the branch-isolation guard to confirm the migration branch has not modified or removed any Render/Vercel-owned configuration file (see Step 14):
   ```bash
   python scripts/branch_isolation_guard.py
   ```
2. Merge the migration branch (`migration-fly-io` / `feature/migration-to-fly-io`) into the production branch (`main`):
   ```bash
   git checkout main
   git merge feature/migration-to-fly-io
   git push origin main
   ```
3. The merge activates `.github/workflows/deploy-fly.yml`, whose `on.push.branches` is scoped to `main`. From this point on, every commit pushed to `main` automatically deploys the backend to `coiffeuse-backend` and the frontend to `coiffeuse-frontend` (via two independent, parallel jobs). Manual `flyctl deploy` is no longer required for ongoing deployments.
4. Redirect production traffic to the fly.io Apps (update DNS / custom domains to point at `coiffeuse-frontend`, and trim `CORS_ALLOWED_ORIGINS` on the backend to the fly.io frontend domain only):
   ```bash
   flyctl secrets set CORS_ALLOWED_ORIGINS="https://coiffeuse-frontend.fly.dev" -a coiffeuse-backend
   ```

---

## Step 12: Suspend Render and Vercel (start the 14-day rollback window)

1. At Cutover, **suspend** (do **not** delete) both the Render backend service and the Vercel frontend deployment:
   - Render dashboard → the web service → **Suspend**.
   - Vercel dashboard → the project → pause/disable the production deployment (or repoint the domain away).
2. Record the Cutover timestamp. Both Render and Vercel must be retained in a **suspended, non-deleted state for no less than 14 calendar days** measured from Cutover — regardless of whether traffic is later reverted to them.

---

## Step 13: Rollback procedure (during the 14-day window)

If, after traffic is redirected, the fly.io deployment exhibits a service outage, a data-integrity error, or a performance degradation beyond an acceptable threshold — **regardless of whether data loss has already occurred**:

1. **Reactivate** the suspended Render backend and Vercel frontend:
   - Render dashboard → the web service → **Resume**.
   - Vercel dashboard → re-enable / re-point the production deployment.
2. **Revert production traffic** back to Render + Vercel (repoint DNS / custom domains back to Vercel, and restore the frontend's `REACT_APP_API_URL` / CORS configuration to the Render backend as it was pre-Cutover).
3. Investigate the fly.io issue before attempting Cutover again.

Because Render/Vercel were suspended (not deleted), and the reproduction script never modified Production_Database, the old deployment is intact and ready to resume.

---

## Step 14: Decommission Render and Vercel (only after the 14-day window)

1. **Do not decommission** either the Render_Deployment or the Vercel_Deployment until the full 14-day rollback period has elapsed.
2. Once the 14 days have passed **and** the fly.io deployment has been running smoothly, decommission **both together** (never one without the other):
   - Delete the Render web service and the Render PostgreSQL database (ensure the fly.io SQLite copy is confirmed good and, if desired, take a final `pg_dump` backup first).
   - Delete the Vercel project / production deployment.
   - Cancel any paid Render plan.
3. Before merge, and any time you want to confirm the migration branch did not disturb Render/Vercel config, run the branch-isolation guard, which runs `git diff main...<migration-branch>` against a known list of Render/Vercel-owned files and fails if any were modified or removed:
   ```bash
   python scripts/branch_isolation_guard.py
   ```
   Note: the migration intentionally changes shared backend source (`backend/app.py`, `backend/config.py` — env validation, CORS allow-list, WAL pragma, removal of Postgres-only engine options); those are expected and are **not** flagged by the guard, which only protects platform-specific Render/Vercel config files.

---

## Rollback Plan (summary)

| Situation | Action |
|-----------|--------|
| fly.io outage / data error / perf degradation after Cutover | Resume suspended Render + Vercel, revert traffic (Step 13) |
| Need to refresh fly.io data before Cutover | Re-run `scripts/reproduce_prod_data.py` (Step 7) — safe and re-runnable |
| Accidental change to Render/Vercel config on the migration branch | Revert the change; verify with `branch_isolation_guard.py` (Step 14) |

Retain Render + Vercel suspended for **≥ 14 days** from Cutover before decommissioning, and decommission both together.
