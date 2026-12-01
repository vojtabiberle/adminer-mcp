# RFC-0003: Integration tests across drivers and an Adminer release canary

- **Status:** Implemented
- **Author:** Vojtěch Biberle
- **Date:** 2026-12-01
- **Follows:** PRD-0002 (R11–R14, R16)
- **Resulting ADRs:** ADR-0019

## Summary

Run the same integration scenarios against PostgreSQL, MySQL and MariaDB. Each server is tested in several LTS versions, and through Adminer with the native PHP extension and with PDO. The tests stop depending on the Adminer version, so they can run against any release. A scheduled workflow builds the newest Adminer release, records new fixtures, runs the full matrix, and opens a GitHub issue when something breaks.

## Motivation

- PRD-0002 needs the tool scenarios on three servers, several versions and two PHP extensions. Copying `tests/integration/test_tools.py` per driver would make the copies drift apart.
- Adminer releases come out about every two weeks. The parser depends on undocumented markup (the checklist in [adminer-protocol.md](../adminer-protocol.md#parser-markup-dependencies-checklist-for-version-changes)). Today the only signal is the "untested version" warning, and it appears only after the real server is upgraded.
- Today the tests cannot run against another version. Fixtures are in `tests/fixtures/adminer-6.3.1/`, the parser tests read that directory directly, and integration tests such as `assert result["warnings"] == []` fail on any untested version because of the version warning.

## Proposal

### Docker environment

`docker/compose.yml`. Every database image is a variable with a default, so CI can choose the version:

| Service | Image | Note |
|---|---|---|
| `adminer` | `docker/adminer/Dockerfile`, target `native` | extensions `pgsql` and `mysqli`, at `127.0.0.1:8088` |
| `adminer-pdo` | same Dockerfile, target `pdo` | only `pdo_pgsql` and `pdo_mysql`, so Adminer has to use PDO, at `127.0.0.1:8089`. PostgreSQL through PDO_PgSQL is covered at no extra cost |
| `postgres` | `${POSTGRES_IMAGE:-postgres:17}` | unchanged seed |
| `mysql` | `${MYSQL_IMAGE:-mysql:8.4}` | `--character-set-server=utf8mb4 --log-bin-trust-function-creators=1`, seed `docker/mysql/init.sql` |
| `mariadb` | `${MARIADB_IMAGE:-mariadb:11.8}` | the same flags and the same seed |

The Dockerfile keeps `ADMINER_VERSION` and `ADMINER_SHA256` as build args, and the checksum check is never skipped.

`docker/mysql/init.sql` runs on both servers (checked in the spike, RFC-0002). It contains the parser edge cases from the PostgreSQL seed, translated: NULL and empty string, multi-line text, HTML characters, emoji, JSON, `DECIMAL(30,10)`, `BLOB` (UTF-8 and not), `CHAR`, `SET`, a URL and an e-mail, the table `big` with 1,500 rows, a view, a second database, a foreign key, a composite and a prefix index, an InnoDB `log` table and a MyISAM `mylog` table, writing functions for both, a table with a trigger, a procedure that returns two result sets, and the users `reader` (`SELECT`, `EXECUTE`) and `writer` (+ DML). The admin profile uses `root`. All values are fixed (no `CURRENT_TIMESTAMP` in seeded rows), so fixtures do not change between recordings. `ANALYZE TABLE` at the end keeps `estimated_rows` stable. Both seeds must work on the oldest version in the matrix.

### Test matrix

The versions follow ADR-0019: every LTS line that is supported upstream or left support less than 12 months ago. Initial list:

| Server | Versions |
|---|---|
| PostgreSQL | 14, 15, 16, 17, 18 |
| MySQL | 8.0, 8.4 |
| MariaDB | 10.6, 10.11, 11.4, 11.8 (plus 12.3 if it is an LTS release; check during implementation) |

The matrix is stored once, in `.github/test-matrix.json`. Both workflows read it with `fromJSON`, and `development.md` refers to it.

| Workflow | Server versions | Adminer extension |
|---|---|---|
| CI (push, PR) | all | native for all; PDO for the newest version of each server |
| Canary | all | native and PDO for all |

With the initial list, CI has 14 integration jobs and the canary has 22.

### Integration test layout

```
tests/integration/
  backends.py        # Backend spec: driver, server, Adminer URL, users, expected texts and values
  conftest.py        # backend fixture (parametrized), profiles, version check
  test_contract.py   # shared scenarios, run once per backend
  test_pgsql.py      # schemas, search_path, transactional DDL, notices, …
  test_mysql.py      # MySQL + MariaDB: guard bypasses, MyISAM, warnings, silent rollback, EXPLAIN flavor
```

- `test_contract.py` gets today's scenarios from `test_tools.py`, written with values from the backend spec (for example the error text for a missing table, or the database list). Values that differ by server version or extension (for example `bigint(20)` on MariaDB, `columns[].table` with PDO, P1–P2 in RFC-0002) are in the spec, not in `if` branches inside the tests. A scenario that does not apply to a backend is not skipped silently. It belongs in a driver module.
- Selection: `IT_BACKENDS=pgsql,mysql,mariadb` (default: all) and `IT_ADMINER=native|pdo` (default `native`). If Adminer is not reachable, all integration tests are skipped, as today. If Adminer is up but a selected database server is not, the tests **fail** with a clear message: a missing service must not turn into a green run.
- `IT_EXPECTED_SERVER_VERSION` (set by CI from the matrix) is checked against `VERSION()` / `version()`, so a job cannot test a different image by mistake.
- Markers `pgsql`, `mysql`, `mariadb` let a developer run one backend: `pytest -m mysql`.

### Version-independent tests

- `ADMINER_EXPECTED_VERSION` (default: the pinned version from the Dockerfile) tells the tests which version they talk to. A session-level check fails if `client.version` differs, so the canary cannot test a cached image by mistake.
- If the expected version is not in `TESTED_VERSIONS`, the tests remove exactly the "not tested" warning from `warnings` before their assertions, and check once that this warning is present.
- Fixtures move to `tests/fixtures/adminer-<version>/<backend>/`, where the backend is one of `pgsql`, `pgsql-pdo`, `mysql`, `mysql-pdo`, `mariadb`, `mariadb-pdo` (the existing files go to `pgsql/`). Fixtures are recorded from the default server versions; the version matrix is covered by the integration tests. `record.py` gets `--version`, `--backend` and `--out`.
- Parser and client unit tests are parametrized over the fixture directories in `ADMINER_FIXTURE_DIRS` (default: all directories present). Expected values come from the seed, not from the Adminer version, so the same assertions apply to new recordings.

### CI

`.github/workflows/ci.yml` (push and PR): the `integration` job becomes a matrix from `test-matrix.json` (see the table above). Each job starts one Adminer service and one database service, for example `MYSQL_IMAGE=mysql:8.0 docker compose up -d --build --wait adminer mysql`, and runs `pytest tests/integration` with `IT_BACKENDS`, `IT_ADMINER` and `IT_EXPECTED_SERVER_VERSION`. The job name contains the server, the version and the extension.

`.github/workflows/adminer-canary.yml` (new):

- **Triggers:** `schedule` weekly (Monday 05:00 UTC) and `workflow_dispatch` with the input `adminer_version` (default `latest`).
- **Resolve:** a first job calls `gh api repos/vrana/adminer/releases/latest` (or `releases/tags/v<version>`). The version is the tag; the checksum is the `digest` (`sha256:…`) of the asset `adminer-<version>.php`. If the asset or the digest is missing, the job fails: GitHub provides digests for release assets, and a release without one needs a look.
- **Fixtures job:** builds both Adminer targets with these build args, starts the default server versions, runs `record.py` for all six backends into `tests/fixtures/adminer-<version>/`, then runs `pytest tests/unit` with `ADMINER_FIXTURE_DIRS` set to the pinned and the new directory. It uploads the new fixtures and a structural diff against the pinned fixtures (tags and classes only, without text, tokens and times) as an artifact. The artifact is the starting point for an upgrade ([development.md](../development.md#new-adminer-version)).
- **Integration jobs:** the full matrix (all versions × both extensions) with `ADMINER_EXPECTED_VERSION=<version>`.
- **Notify:** a final job (`if: always()`) opens an issue with the label `adminer-canary`, or comments on the open one, when any job failed. The issue gets the Adminer version, the failing matrix entries with their server versions, and a link to the run. When all jobs pass, the job closes an open issue with a comment. Permissions: `contents: read`, `issues: write`.
- If the newest release is the pinned version, the canary still runs. It then checks newer patch versions of the database images.

GitHub disables scheduled workflows after 60 days without activity in the repository. The README says so, and says that `workflow_dispatch` re-enables the schedule.

## Alternatives considered

- **Compare recorded HTML with the pinned fixtures and fail on any difference** – fails on harmless changes (a new link in the footer, a changed `title`). The parser tests check what matters, and the structural diff is only an artifact.
- **Dependabot or Renovate for the Adminer version** – the Adminer file is downloaded with `curl` in the Dockerfile, so no ecosystem tracks it. A custom Renovate regex manager could open a PR for each release, which also runs the tests. That would replace the schedule, not the version independence. It can be added later.
- **Run the canary for every PR** – a new Adminer release would make unrelated PRs red. The pinned version stays the gate for PRs.
- **Only the newest server versions** – faster, but older versions on real servers are a common source of differences (`information_schema`, EXPLAIN syntax, error texts). Rejected in PRD-0002.
- **Install both extensions in one container and switch with `ext=pdo` in the URL** – the client would have to add a parameter to every request, and that is not how a real server with only PDO behaves.

## Impact

- **Compatibility:** none for users. For contributors, the fixture paths, the test layout and the compose variables change.
- **CI time:** 14 integration jobs in parallel instead of one, each with one Adminer and one database container (about 1–2 minutes each). The canary runs 22 jobs once a week.
- **Security:** the canary downloads a new PHP file and runs it only in the CI container. The checksum comes from the GitHub release metadata over HTTPS, so it protects against a broken download, not against a compromised release. The pinned build for PRs keeps the checksum in the repository.

## Testing

- The canary runs by hand against `6.3.1` (expected: green) and against `6.3.0` and `6.2.0` (expected: green or a real finding).
- A forced failure (a wrong `ADMINER_EXPECTED_VERSION`) opens the issue, and the next green run closes it.

## Rollout plan

1. Move the fixtures to `adminer-6.3.1/pgsql/`, parametrize the unit tests over fixture directories, add `--version/--backend/--out` to `record.py`.
2. Split `test_tools.py` into `backends.py`, `test_contract.py` and `test_pgsql.py` for PostgreSQL alone. Add the compose image variables, the PDO Adminer target, `test-matrix.json` and the CI matrix for PostgreSQL. Fix whatever the older PostgreSQL versions reveal.
3. Add the `mysql` and `mariadb` services, the seed, the backend specs and the MySQL matrix entries, together with RFC-0002.
4. The canary workflow.
5. Update [development.md](../development.md) (test environment, matrix, new Adminer version, new driver) and the README.

## Open questions

None. Resolved in PRD-0002 ("Decisions").

## Implementation notes

- The version list in `.github/test-matrix.json` follows the rule of ADR-0019 as of 2026-12-01 (endoflife.date): PostgreSQL 14–19, MySQL 8.0, 8.4 and 9.7, MariaDB 10.6, 10.11, 11.4, 11.8 and 12.3. The initial list in this RFC missed MySQL 9.7 LTS (released 2026-04-21), MariaDB 12.3 LTS (2026-05-28) and PostgreSQL 19 (2026-11-19). CI therefore has 17 integration jobs and the canary 28.
- The default images of `docker/compose.yml` stay PostgreSQL 17, MySQL 8.4 and MariaDB 11.8; the fixtures are recorded from them.
- The matrix found one difference already: MySQL 9.7 with `enforce_gtid_consistency` (see RFC-0002, implementation notes).
- `tests/fixtures/structure.py` writes the markup skeleton for the canary diff.
- The tests import helpers as `tests.…` (pytest `pythonpath = ["."]`).
