# ADR-0019: Version-independent tests and a weekly canary against the newest Adminer

- **Status:** Accepted
- **Date:** 2026-12-01
- **Related:** PRD-0002, RFC-0003, ADR-0002, ADR-0003

## Context

The MCP server depends on undocumented Adminer HTML and behavior (ADR-0002, ADR-0003). Adminer released 6.1.2, 6.2.0, 6.3.0 and 6.3.1 between 10 October and 20 November 2026. The tests run only against the pinned version 6.3.1. Nobody is told when a new release breaks the parser, the login, or an assumption such as the rollback marker (ADR-0017), until the real server is upgraded.

## Decision

- The tests are independent of the Adminer version. The expected version is an input (`ADMINER_EXPECTED_VERSION`). Fixtures are stored per version and backend, and the parser tests run over every fixture directory with expectations taken from the seed data (RFC-0003).
- PRs and pushes are tested only against the pinned Adminer version, with the checksum stored in the repository.
- The integration tests run against every LTS line of each server that is supported upstream or left support less than 12 months ago (initially PostgreSQL 14–18, MySQL 8.0 and 8.4, MariaDB 10.6–11.8), and through Adminer with the native PHP extension and with PDO. The matrix is stored once in `.github/test-matrix.json`. PRs run all server versions with the native extension and PDO for the newest version of each server; the canary runs everything (RFC-0003).
- When a line leaves the 12-month window, it is removed from the matrix in a normal PR, and the minimum supported version in the README changes with it.
- A scheduled workflow runs every week, and also by hand for a chosen version. It builds the newest release, with the checksum taken from the GitHub release `digest`. It records fixtures, and runs the unit tests over the old and the new fixtures and the integration tests against all backends.
- A failure opens or updates one GitHub issue labeled `adminer-canary`, and the next green run closes it. The run uploads the new fixtures and a structural diff as an artifact.

## Alternatives considered

- **Only the "untested version" warning at runtime** – shows a problem only in production, after the upgrade.
- **Renovate or Dependabot PR per Adminer release** – Adminer is downloaded with `curl`, so this needs a custom regex manager. A PR per release (about every two weeks) also means manual work even when nothing breaks. It can be added later on top of this decision.
- **Fail when the recorded HTML differs from the pinned fixtures** – too many false alarms from harmless markup changes.
- **Only fail the workflow, no issue** – GitHub then notifies only the user who last changed the cron schedule, and the failure is easy to miss.

## Consequences

- Upgrading `TESTED_VERSIONS` becomes routine: the canary artifact already contains the new fixtures and the diff.
- The canary needs the permission `issues: write`. GitHub disables scheduled workflows after 60 days without repository activity, so the README says how to re-enable the schedule.
- The canary also tests newer patch versions of the database images, so a failure can come from the database and not from Adminer. The issue names both versions.
- CI gets bigger: about 14 integration jobs per push and 22 per canary run. This is accepted in exchange for catching version-specific differences before users do.
