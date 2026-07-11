# Implementation Plan: Fly.io Migration

## Overview

This plan implements the code-level artifacts required to migrate the Coiffeuse application to fly.io: backend and frontend Dockerfiles/fly.toml configs, startup validation and CORS logic in the Flask backend, the frontend build-time URL validator, the production data reproduction tooling, the cost-report calculation logic, the GitHub Actions deploy workflow, and the migration documentation. Property-based tests (using Hypothesis for Python and fast-check for JavaScript) validate the seven correctness properties from the design document; unit and integration tests cover the remaining examples and edge cases. Manual/infrastructure-only actions (provisioning Fly Apps and Volumes, running `flyctl deploy`, configuring GitHub secrets, performing the actual Cutover) are out of scope for this plan and are instead captured as documented steps in `migration-plan.md` (Task 10).

## Tasks

- [x] 1. Backend fly.io deployment artifacts and startup validation
  - [x] 1.1 Create `backend/Dockerfile` and `backend/fly.toml`
    - Add the Dockerfile (Python 3.11-slim base, `pip install -r requirements.txt`, `gunicorn` entrypoint) and `fly.toml` (with `release_command = "flask db upgrade"`, `[[mounts]]` for the `coiffeuse_data` volume at `/data`, and `[http_service]`/`[[vm]]` sections) exactly as specified in the design
    - _Requirements: 3.1, 3.2, 3.3, 5.2, 5.3_
  - [x] 1.2 Write unit test for `Config.SQLALCHEMY_DATABASE_URI` wiring
    - Confirm the URI reflects `DATABASE_URL` when set, and falls back to the existing SQLite default when unset
    - _Requirements: 3.2, 5.1, 5.2_
  - [x] 1.3 Implement required environment variable validation in `create_app()`
    - Before `db.init_app`, check `DATABASE_URL` and `CORS_ALLOWED_ORIGINS` are set and non-empty; raise `RuntimeError(f"Missing required environment variable: {name}")` otherwise
    - _Requirements: 3.6_
  - [x] 1.4 Write unit tests for environment variable validation
    - Test each required variable individually raises with the correct variable name when missing
    - _Requirements: 3.6_
  - [x] 1.5 Implement Fly_Database file-access startup check
    - Before `db.init_app`, verify the SQLite file's directory exists and is writable; raise `RuntimeError("Fly_Database file is not accessible: <path>")` otherwise
    - _Requirements: 5.4_
  - [x] 1.6 Write unit tests for the file-access check
    - Test the check raises when the directory is missing or not writable, and passes when writable
    - _Requirements: 5.4_
  - [x] 1.7 Write unit test simulating a migration failure at startup
    - Simulate `flask db upgrade` exiting non-zero (e.g., a bad revision) and confirm the process does not reach a state where it serves requests
    - _Requirements: 3.4_
  - [x] 1.8 Remove `SQLALCHEMY_ENGINE_OPTIONS` and add SQLite WAL mode pragma
    - Remove the Postgres-only pooling options from `Config`; add `db.session.execute(text("PRAGMA journal_mode=WAL"))` in `create_app()` after `db.init_app`
    - _Requirements: 5.1, 5.2_
  - [x] 1.9 Implement CORS allow-list with exact and wildcard subdomain matching
    - Replace the permissive `CORS(app)` call with an allow-list built from `CORS_ALLOWED_ORIGINS`, supporting exact domains and `https://*.vercel.app`-style wildcard patterns
    - _Requirements: 3.5_
  - [x] 1.10 Write property test for Property 6 (CORS allow-list decision)
    - **Property 6: The CORS allow-list decision matches independent allow-list membership**
    - **Validates: Requirements 3.5**

- [x] 2. Checkpoint - Ensure all backend tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 3. Frontend fly.io deployment artifacts and build-time validation
  - [x] 3.1 Create `frontend/Dockerfile` and `frontend/fly.toml`
    - Add the multi-stage Dockerfile (Node build stage with `ARG REACT_APP_API_URL`, `serve -s build` runtime stage) and `fly.toml` (with `[build.args]` and `[http_service]`) exactly as specified in the design
    - _Requirements: 4.1, 4.2, 4.3_
  - [x] 3.2 Implement `frontend/scripts/validate-api-url.js`
    - Fail with a non-zero exit and a message naming `REACT_APP_API_URL` if the variable is missing or does not parse as an absolute URL via `new URL(value)`; wire it into the Docker build before `npm run build`
    - _Requirements: 4.4_
  - [x] 3.3 Write property test for Property 7 (`REACT_APP_API_URL` validator) using fast-check
    - **Property 7: The `REACT_APP_API_URL` build-time validator accepts only syntactically valid absolute URLs**
    - **Validates: Requirements 4.4**

- [x] 4. Checkpoint - Ensure all frontend tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 5. Production data reproduction tooling
  - [x] 5.1 Implement the read-only write-guard SQL classifier
    - Write a function that classifies a SQL statement string as read-only (`SELECT`, `COPY ... TO`, `SHOW`) or write/schema-modifying (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `CREATE`), case- and whitespace-insensitive, and rejects non-read-only statements before they are sent to Production_Database
    - _Requirements: 6.6, 6.7_
  - [x] 5.2 Write property test for Property 5 (write-guard classification)
    - **Property 5: The read-only write-guard rejects all write statements and allows all read statements**
    - **Validates: Requirements 6.7**
  - [x] 5.3 Implement the row-count verification function
    - Write `verify_row_counts(expected_counts, actual_counts) -> ReproductionResult`, returning `matched=True` with an empty mismatch list only when every table's counts are equal, otherwise a `ReproductionResult` with `TableMismatch` entries for every differing table
    - _Requirements: 6.2, 6.3_
  - [x] 5.4 Write property test for Property 3 (row-count verification)
    - **Property 3: Row-count verification reports exactly the mismatched tables**
    - **Validates: Requirements 6.2, 6.3**
  - [x] 5.5 Implement the sample-size calculation function
    - Write a pure function returning `min(10, row_count)` for the content-level sampling check
    - _Requirements: 6.4_
  - [x] 5.6 Write property test for Property 4 (sample size bound)
    - **Property 4: Sample size never exceeds 10 or the table's row count**
    - **Validates: Requirements 6.4**
  - [x] 5.7 Implement `scripts/reproduce_prod_data.py` orchestration script
    - Open a read-only connection (wrapped with the write-guard from 5.1) to Production_Database; read `Customer` then `Appointment` rows; write them into a new SQLite file via `backend/models.py` classes bound to a separate engine, preserving primary keys; run `verify_row_counts`; on mismatch, print each `TableMismatch`, delete the incomplete file, and exit non-zero without touching the live database file; on match, run the sampling check and then atomically `os.replace()` the live file with the new one
    - _Requirements: 6.1, 6.3, 6.5, 6.6_
  - [x] 5.8 Write integration test running the reproduction procedure against a seeded test database
    - Seed a test Production_Database-equivalent, run the script twice in succession, and confirm both runs succeed with matching row counts and no modification to the source data
    - _Requirements: 6.1, 6.5_

- [x] 6. Checkpoint - Ensure all data reproduction tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 7. Cost analysis calculation logic (SKIPPED — descoped by user; cost analysis deemed overkill)
  - [ ] 7.1 Implement the cost comparison calculator (SKIPPED)
    - Write a function that computes savings as `current_cost - projected_cost` and sets a `not_cost_justified` flag when `projected_cost > current_cost`, given two non-negative USD values
    - _Requirements: 1.3, 1.7_
  - [ ] 7.2 Write property test for Property 1 (cost comparison arithmetic) (SKIPPED)
    - **Property 1: Cost comparison arithmetic is consistent with its inputs**
    - **Validates: Requirements 1.3, 1.7**
  - [ ] 7.3 Implement the largest-cost-category identifier (SKIPPED)
    - Write a function that returns the category with the maximum value from a non-empty mapping of category to USD cost, breaking ties deterministically by category name
    - _Requirements: 1.5_
  - [ ] 7.4 Write property test for Property 2 (largest cost category) (SKIPPED)
    - **Property 2: Largest cost category is the true maximum**
    - **Validates: Requirements 1.5**
  - [ ] 7.5 Populate the Cost_Report with fly.io pricing figures and sizing assumptions (SKIPPED)
    - Using the Cost Analysis Methodology in the design, produce the full Cost_Report content: current cost breakdown by line item, projected cost breakdown by resource category (using 7.1/7.3), sizing assumptions (vCPU, memory, volume size, machine counts, region), the pricing retrieval date, and the largest-category and cost-justification results
    - _Requirements: 1.1, 1.2, 1.4, 1.6_
  - [ ] 7.6 Write unit test verifying the Cost_Report contains all required fields (SKIPPED)
    - Assert the produced report includes both cost breakdowns, sizing assumptions, savings figure, largest category, and pricing retrieval date
    - _Requirements: 1.1, 1.2, 1.4, 1.5, 1.6_

- [ ] 8. Checkpoint - Ensure all cost report tests pass (SKIPPED — no cost tests to run)
  - Ensure all tests pass, ask the user if questions arise.

- [x] 9. CI/CD automated deployment workflow and branch isolation guard
  - [x] 9.1 Create `.github/workflows/deploy-fly.yml`
    - Add the `deploy-backend` and `deploy-frontend` jobs (no `needs:` dependency between them), each checking out the repo, installing `flyctl`, and running `flyctl deploy --remote-only -c <app>/fly.toml` with `FLY_API_TOKEN` from `secrets.FLY_API_TOKEN`; scope `on.push.branches` to `main` only
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5_
  - [x] 9.2 Write a static test asserting the workflow's trigger branch scope
    - Parse `deploy-fly.yml` and assert `on.push.branches` contains `main` and does not contain `migration-fly-io`
    - _Requirements: 10.2_
  - [x] 9.3 Implement a branch-isolation guard script
    - Write a script that runs `git diff main...migration-fly-io -- <path>` against a known list of Render/Vercel-owned files and fails if any are modified or removed
    - _Requirements: 2.3, 2.4_
  - [x] 9.4 Write unit tests for the branch-isolation guard script
    - Test the script flags a diff touching a protected file and passes when no protected file is touched
    - _Requirements: 2.3, 2.4_

- [x] 10. Migration documentation
  - [x] 10.1 Write `migration-plan.md`
    - Enumerate, as ordered numbered steps at a granularity consistent with `migration-render-to-railway.md`: provisioning steps for both Fly Apps and the Fly Volume; the data export/import/row-count-verification steps; the full completed Cost_Report content from Task 7.5; the Cutover and rollback steps (14-day retention, `FLY_API_TOKEN` secret setup before merge, the branch merge itself, decommissioning steps); and the pre-Cutover validation checklist from Requirement 7 Acceptance Criterion 1
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5_

- [x] 11. Pre-cutover validation integration tests
  - [x] 11.1 Write end-to-end CRUD integration test for Customer and Appointment
    - Create, update, and delete one Customer and one Appointment through the API and confirm each step's success response and that subsequent reads reflect the expected state
    - _Requirements: 7.1_
  - [x] 11.2 Write integration test for SPA fallback routing
    - Confirm requests to `/`, a client-side route (e.g., `/appointments`), and a nonexistent path all return the built `index.html`
    - _Requirements: 4.3_
  - [x] 11.3 Write integration test for SQLite persistence across restarts
    - Write a marker row, simulate a process restart against the same volume-backed file, and confirm the marker row is still present
    - _Requirements: 5.3_

- [x] 12. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional (test-related) and can be skipped for a faster MVP; core implementation tasks (unmarked) should always be completed.
- Provisioning Fly Apps/Volumes, running `flyctl deploy`, configuring the `FLY_API_TOKEN` GitHub secret, and performing the actual Cutover/rollback are infrastructure and operational actions documented in `migration-plan.md` (Task 10) rather than coding tasks — they are outside the scope of this task list.
- Property tests use Hypothesis (Python) and fast-check (JavaScript), each configured for a minimum of 100 iterations, tagged `# Feature: fly-io-migration, Property N: <property title>`.

## Task Dependency Graph

```mermaid
graph TD
    1[1. Backend fly.io artifacts and startup validation] --> 2[2. Checkpoint: backend tests]
    2 --> 3[3. Frontend fly.io artifacts and build-time validation]
    3 --> 4[4. Checkpoint: frontend tests]
    4 --> 5[5. Production data reproduction tooling]
    5 --> 6[6. Checkpoint: data reproduction tests]
    6 --> 7[7. Cost analysis calculation logic]
    7 --> 8[8. Checkpoint: cost report tests]
    8 --> 9[9. CI/CD workflow and branch isolation guard]
    9 --> 10[10. Migration documentation]
    10 --> 11[11. Pre-cutover validation integration tests]
    11 --> 12[12. Final checkpoint: all tests pass]
```

```json
{
  "waves": [
    { "wave": 1, "tasks": ["1"], "description": "Backend fly.io artifacts and startup validation" },
    { "wave": 2, "tasks": ["2"], "description": "Checkpoint - backend tests pass" },
    { "wave": 3, "tasks": ["3"], "description": "Frontend fly.io artifacts and build-time validation" },
    { "wave": 4, "tasks": ["4"], "description": "Checkpoint - frontend tests pass" },
    { "wave": 5, "tasks": ["5"], "description": "Production data reproduction tooling" },
    { "wave": 6, "tasks": ["6"], "description": "Checkpoint - data reproduction tests pass" },
    { "wave": 7, "tasks": ["7"], "description": "Cost analysis calculation logic" },
    { "wave": 8, "tasks": ["8"], "description": "Checkpoint - cost report tests pass" },
    { "wave": 9, "tasks": ["9"], "description": "CI/CD workflow and branch isolation guard" },
    { "wave": 10, "tasks": ["10"], "description": "Migration documentation" },
    { "wave": 11, "tasks": ["11"], "description": "Pre-cutover validation integration tests" },
    { "wave": 12, "tasks": ["12"], "description": "Final checkpoint - all tests pass" }
  ]
}
```
