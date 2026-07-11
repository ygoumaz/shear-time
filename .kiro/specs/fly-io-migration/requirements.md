# Requirements Document

## Introduction

This feature covers the migration of the Coiffeuse application's hosting from its current split deployment (Flask backend on Render, React frontend on Vercel) to a unified deployment on fly.io. The current combined hosting cost is $13.30/month on Render (frontend hosting on Vercel is currently free-tier).

The migration must not follow a big-bang cutover. Instead, a duplicate deployment SHALL be stood up on fly.io alongside the existing Render/Vercel deployment, using a dedicated branch, with production data reproduced into the new deployment so it can be validated before the old deployment is decommissioned. Because a cost reduction is the primary motivation, a cost analysis comparing the current hosting cost against the projected fly.io cost SHALL be produced and confirmed before the old deployment is decommissioned.

## Glossary

- **Backend_Service**: The Flask application (in `backend/`) that exposes the REST API and connects to the Database.
- **Frontend_Service**: The React single-page application (in `frontend/`, built with Create React App) that consumes the Backend_Service API.
- **Render_Deployment**: The currently active production deployment of the Backend_Service, hosted on Render.
- **Vercel_Deployment**: The currently active production deployment of the Frontend_Service, hosted on Vercel.
- **Fly_Backend_Deployment**: The new deployment of the Backend_Service on fly.io created by this migration.
- **Fly_Frontend_Deployment**: The new deployment of the Frontend_Service on fly.io created by this migration.
- **Production_Database**: The database instance backing the Render_Deployment (PostgreSQL, per `psycopg2` dependency and `DATABASE_URL` configuration).
- **Fly_Database**: The persistent data store backing the Fly_Backend_Deployment on fly.io, implemented as a SQLite database file stored on a Fly Volume attached to the Fly_Backend_Deployment's Machine.
- **Migration_Branch**: A dedicated version control branch used to develop and validate the fly.io deployment configuration without altering the code path used by Render_Deployment or Vercel_Deployment.
- **Cost_Report**: A document comparing the monthly cost of the Render_Deployment plus Vercel_Deployment against the projected monthly cost of the Fly_Backend_Deployment plus Fly_Frontend_Deployment.
- **Migration_Engineer**: The person (repository owner) performing and approving the migration.
- **Cutover**: The act of decommissioning the Render_Deployment and Vercel_Deployment after the Fly_Backend_Deployment and Fly_Frontend_Deployment have been validated.
- **Fly_Deploy_Workflow**: The GitHub Actions workflow that deploys the Backend_Service and the Frontend_Service to the Fly_Backend_Deployment and the Fly_Frontend_Deployment respectively.

## Requirements

### Requirement 1: Cost Analysis

**User Story:** As a Migration_Engineer, I want a cost comparison between the current Render/Vercel hosting and projected fly.io hosting, so that I can confirm the migration produces real cost savings before investing further effort.

#### Acceptance Criteria

1. THE Cost_Report SHALL state the current monthly cost of the Render_Deployment and the Vercel_Deployment in US dollars (USD), broken down by billed line item (e.g., service plan, add-ons) for each service.
2. THE Cost_Report SHALL state a projected monthly cost of the Fly_Backend_Deployment and the Fly_Frontend_Deployment in US dollars (USD), broken down by fly.io resource category (compute, persistent storage, bandwidth), with each category's cost calculated from fly.io's published pricing rates in effect at the time the Cost_Report is produced.
3. THE Cost_Report SHALL state the projected monthly savings or additional cost, in US dollars (USD), as the difference between the current monthly cost stated in Criterion 1 and the projected monthly cost stated in Criterion 2.
4. THE Cost_Report SHALL identify the fly.io resource sizing assumptions used to produce the projected monthly cost, including: number of vCPUs and CPU type (shared or performance) per machine, memory allocated per machine in MB, persistent volume size in GB, number of machine instances, and the deployment region.
5. THE Cost_Report SHALL identify which fly.io resource category from Criterion 2 contributes the largest share of the projected monthly cost.
6. THE Cost_Report SHALL state the date on which the fly.io pricing rates used in Criterion 2 were retrieved from fly.io's published pricing documentation.
7. IF the projected monthly cost of the Fly_Backend_Deployment and the Fly_Frontend_Deployment is greater than the current monthly cost of the Render_Deployment and the Vercel_Deployment, THEN THE Cost_Report SHALL flag the migration as not cost-justified and state the reason.

### Requirement 2: Isolated Migration Branch

**User Story:** As a Migration_Engineer, I want the fly.io migration work isolated to a dedicated branch, so that the existing Render_Deployment and Vercel_Deployment are not affected while the new deployment is being built and validated.

#### Acceptance Criteria

1. THE Migration_Engineer SHALL make all fly.io configuration changes for the Backend_Service, the Frontend_Service, and the Fly_Database exclusively on the Migration_Branch, and SHALL NOT commit fly.io configuration changes to the branch currently used by the Render_Deployment or the Vercel_Deployment.
2. WHILE the Migration_Branch has not been merged into the branch currently used by the Render_Deployment and the Vercel_Deployment, THE Render_Deployment and THE Vercel_Deployment SHALL continue to build and deploy from that branch, and commits to the Migration_Branch SHALL NOT trigger a build or deploy of the Render_Deployment or the Vercel_Deployment.
3. WHEN the Migration_Engineer adds fly.io configuration files to the Migration_Branch, THE Migration_Branch SHALL contain configuration files for the Backend_Service and the Frontend_Service without removing or modifying any existing Render_Deployment or Vercel_Deployment configuration file present on the branch currently used by the Render_Deployment and the Vercel_Deployment.
4. IF a commit on the Migration_Branch modifies or removes a configuration file used by the Render_Deployment or the Vercel_Deployment, THEN THE Migration_Engineer SHALL revert that change on the Migration_Branch, and THE Render_Deployment and THE Vercel_Deployment configuration SHALL remain as they were prior to the commit.

### Requirement 3: Fly.io Backend Deployment

**User Story:** As a Migration_Engineer, I want the Backend_Service deployed to fly.io, so that the API can run independently of Render.

#### Acceptance Criteria

1. THE Fly_Backend_Deployment SHALL run the Backend_Service such that, for each REST API endpoint exposed by the Render_Deployment, the Fly_Backend_Deployment exposes an endpoint with the same path, the same HTTP method, and an equivalent response structure.
2. THE Fly_Backend_Deployment SHALL read its Database connection string, including a file-path based connection string identifying the Fly_Database's location on its Fly Volume, from an environment variable, consistent with the existing `DATABASE_URL` configuration in `backend/config.py`.
3. WHEN the Fly_Backend_Deployment starts, THE Fly_Backend_Deployment SHALL apply any pending database migrations to the Fly_Database and SHALL complete that application before serving any REST API request.
4. IF applying database migrations to the Fly_Database fails during startup, THEN THE Fly_Backend_Deployment SHALL fail to start, SHALL NOT serve any REST API request, and SHALL report an error identifying the migration failure.
5. WHILE Cutover has not occurred, THE Fly_Backend_Deployment SHALL restrict inbound Cross-Origin Resource Sharing requests to the domains of the Fly_Frontend_Deployment and the Vercel_Deployment.
6. IF a required environment variable is missing at startup, THEN THE Fly_Backend_Deployment SHALL fail to start, SHALL NOT serve any REST API request, and SHALL report an error identifying the missing variable.

### Requirement 4: Fly.io Frontend Deployment

**User Story:** As a Migration_Engineer, I want the Frontend_Service deployed to fly.io, so that the web UI can run independently of Vercel.

#### Acceptance Criteria

1. THE Fly_Frontend_Deployment SHALL serve the production build of the Frontend_Service.
2. THE Fly_Frontend_Deployment SHALL be configured to send API requests to the Fly_Backend_Deployment through the `REACT_APP_API_URL` build-time environment variable.
3. WHEN a client requests a client-side route handled by `react-router-dom`, THE Fly_Frontend_Deployment SHALL return the same response as the Vercel_Deployment returns for that route, so that the Frontend_Service renders the requested route without a routing error.
4. IF the `REACT_APP_API_URL` build-time environment variable is missing or is not a valid URL when the Fly_Frontend_Deployment build runs, THEN THE build process SHALL fail and SHALL report an error identifying `REACT_APP_API_URL` as missing or invalid.

### Requirement 5: Database Provisioning on Fly.io

**User Story:** As a Migration_Engineer, I want a database provisioned on fly.io, so that the Fly_Backend_Deployment has a persistent data store equivalent to the Production_Database.

#### Acceptance Criteria

1. THE Fly_Database SHALL use SQLite as its database engine.
2. THE Fly_Backend_Deployment SHALL access the Fly_Database using a file-path based connection string, consistent with the `DATABASE_URL` fallback behavior defined in `backend/config.py`.
3. THE Fly_Database SHALL persist its database file on a Fly Volume attached to the Fly_Backend_Deployment's Machine, such that all stored data survives restarts and redeployments of the Fly_Backend_Deployment.
4. IF the Fly_Backend_Deployment cannot open or write to the Fly_Database file at startup, THEN THE Fly_Backend_Deployment SHALL fail to start and SHALL report an error indicating the database file access failure.

### Requirement 6: Production Data Reproduction

**User Story:** As a Migration_Engineer, I want the current production data reproduced in the fly.io deployment, so that I can validate the new deployment against real data before cutover.

#### Acceptance Criteria

1. WHEN the Migration_Engineer runs the data reproduction procedure, THE data reproduction procedure SHALL read every row present in the Production_Database at the time the copy was taken through a read-only connection and SHALL write an equivalent row into the corresponding table of the Fly_Database, such that the Fly_Database contains a copy of every row present in the Production_Database at that time.
2. WHEN the data reproduction procedure completes, THE row count of each table in the Fly_Database SHALL equal the row count of the corresponding table in the Production_Database at the time the copy was taken.
3. IF the row count of any table in the Fly_Database does not match the row count of the corresponding table in the Production_Database after the data reproduction procedure completes, THEN THE data reproduction procedure SHALL report an error identifying each mismatched table and its expected and actual row counts, and SHALL leave the Fly_Database unmodified from its pre-reproduction state until the procedure is re-run.
4. WHEN the data reproduction procedure completes, THE Migration_Engineer SHALL be able to perform a content-level sampling check comparing at least 10 rows per table, or all rows for tables with fewer than 10 rows (including zero rows for empty tables), between the Fly_Database and the corresponding table in the Production_Database.
5. THE Migration_Engineer SHALL be able to re-run the data reproduction procedure to refresh the Fly_Database with a new copy of the Production_Database at any time before Cutover.
6. THE data reproduction procedure SHALL NOT modify or delete any data in the Production_Database.
7. IF the data reproduction procedure attempts to write to the Production_Database, THEN THE data reproduction procedure SHALL abort immediately without completing the write.

### Requirement 7: Pre-Cutover Validation

**User Story:** As a Migration_Engineer, I want to confirm the fly.io deployment works correctly with reproduced data before cutting off Render and Vercel, so that I avoid downtime or data loss.

#### Acceptance Criteria

1. WHEN the Migration_Engineer performs pre-Cutover validation, THE Migration_Engineer SHALL confirm, for at least one Customer record and at least one Appointment record, that: (a) creating the record through the Fly_Frontend_Deployment returns a success response and the record becomes retrievable through the Fly_Backend_Deployment with field values matching the input, (b) updating the record through the Fly_Frontend_Deployment returns a success response and a subsequent read through the Fly_Backend_Deployment reflects the updated field values, and (c) deleting the record through the Fly_Frontend_Deployment returns a success response and a subsequent read through the Fly_Backend_Deployment confirms the record is no longer retrievable.
2. IF any check described in Acceptance Criterion 1 has been performed and has failed for the Fly_Backend_Deployment or the Fly_Frontend_Deployment, THEN THE Migration_Engineer SHALL NOT perform Cutover of the Render_Deployment or the Vercel_Deployment, regardless of whether the Render_Deployment or the Vercel_Deployment are currently serving traffic.
3. THE Migration_Engineer SHALL NOT perform Cutover unless the Cost_Report does not flag the migration as not cost-justified, as defined in Requirement 1 Acceptance Criterion 7.
4. IF any check described in Acceptance Criterion 1 fails during validation, THEN THE Migration_Engineer SHALL NOT perform Cutover, even if that check has not been re-attempted since the failure.

### Requirement 8: Cutover and Rollback

**User Story:** As a Migration_Engineer, I want a documented cutover and rollback path, so that I can decommission Render and Vercel safely or revert if the fly.io deployment has issues.

#### Acceptance Criteria

1. WHEN the Migration_Engineer confirms validation of the Fly_Backend_Deployment and the Fly_Frontend_Deployment, THE Migration_Engineer SHALL redirect production traffic to the Fly_Backend_Deployment and the Fly_Frontend_Deployment.
2. IF the Fly_Backend_Deployment or the Fly_Frontend_Deployment exhibits a service outage, a data integrity error, or a performance degradation exceeding a defined threshold after production traffic has been redirected, THEN THE Migration_Engineer SHALL reactivate the suspended Render_Deployment and the suspended Vercel_Deployment and revert production traffic to the Render_Deployment and the Vercel_Deployment, regardless of whether data loss has already occurred during the migration.
3. WHEN Cutover occurs, THE Migration_Engineer SHALL suspend the Render_Deployment and the Vercel_Deployment and SHALL retain both in a suspended, non-deleted state for a rollback period of no less than 14 calendar days measured from the time Cutover occurred, regardless of whether production traffic has since been reverted to the Render_Deployment and the Vercel_Deployment.
4. THE migration documentation SHALL record the steps required to decommission both the Render_Deployment and the Vercel_Deployment together after the rollback period elapses.
5. IF the rollback period defined in Criterion 3 has not yet elapsed, THEN THE Migration_Engineer SHALL NOT decommission the Render_Deployment or the Vercel_Deployment.
6. WHEN the Migration_Engineer decommissions the Render_Deployment or the Vercel_Deployment after the rollback period elapses, THE Migration_Engineer SHALL decommission both the Render_Deployment and the Vercel_Deployment together.
7. WHEN the Migration_Engineer merges the Migration_Branch into the branch currently used by the Render_Deployment and the Vercel_Deployment as part of Cutover, THE Fly_Deploy_Workflow SHALL begin deploying subsequent commits to that branch to the Fly_Backend_Deployment and the Fly_Frontend_Deployment automatically.

### Requirement 9: Migration Documentation

**User Story:** As a Migration_Engineer, I want a written migration plan, so that the migration steps are repeatable and auditable, consistent with the existing `migration-render-to-railway.md` document.

#### Acceptance Criteria

1. THE migration documentation SHALL enumerate, as an ordered list of numbered steps at a granularity consistent with `migration-render-to-railway.md`, the actions required to provision the Fly_Backend_Deployment and the Fly_Frontend_Deployment, including attaching the Fly Volume that holds the Fly_Database to the Fly_Backend_Deployment's Machine.
2. THE migration documentation SHALL enumerate, as an ordered list of numbered steps, the export of data from the Production_Database, the write of that data into the Fly_Database, and the row-count verification step defined in Requirement 6 Acceptance Criterion 2.
3. THE migration documentation SHALL include the full content of the completed Cost_Report, including the cost breakdowns, the sizing assumptions, and the savings or additional-cost determination defined in Requirement 1.
4. THE migration documentation SHALL enumerate the Cutover and rollback steps defined in Requirement 8, including the rollback period duration stated in Requirement 8 Acceptance Criterion 3, the merge of the Migration_Branch into the branch currently used by the Render_Deployment and the Vercel_Deployment, and the configuration of the `FLY_API_TOKEN` secret referenced in Requirement 10 Acceptance Criterion 4.
5. THE migration documentation SHALL enumerate the pre-Cutover validation steps defined in Requirement 7 Acceptance Criterion 1.

### Requirement 10: Automated Deployment via GitHub Actions

**User Story:** As a Migration_Engineer, I want the Fly_Backend_Deployment and the Fly_Frontend_Deployment to deploy automatically on merge to main, so that Cutover's ongoing deployment process does not require manual `flyctl` commands.

#### Acceptance Criteria

1. THE Migration_Engineer SHALL add the Fly_Deploy_Workflow file exclusively on the Migration_Branch, consistent with Requirement 2 Acceptance Criterion 1.
2. THE Fly_Deploy_Workflow SHALL trigger on a push to the branch currently used by the Render_Deployment and the Vercel_Deployment, and SHALL NOT trigger on a push to the Migration_Branch, consistent with Requirement 2 Acceptance Criterion 2.
3. WHEN a commit is pushed to the branch currently used by the Render_Deployment and the Vercel_Deployment, THE Fly_Deploy_Workflow SHALL deploy the Backend_Service to the Fly_Backend_Deployment and SHALL deploy the Frontend_Service to the Fly_Frontend_Deployment.
4. THE Fly_Deploy_Workflow SHALL authenticate to fly.io using a `FLY_API_TOKEN` value stored as a GitHub Actions secret, and SHALL NOT contain a fly.io authentication token committed to the repository.
5. IF the deploy step for the Backend_Service or the Frontend_Service fails, THEN THE Fly_Deploy_Workflow run SHALL be reported as failed and SHALL NOT be treated as a successful deployment.
