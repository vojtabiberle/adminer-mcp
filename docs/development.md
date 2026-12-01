# Development and testing

## Environment

- Python 3.12+ through `uv` (`uv sync`, `uv run …`).
- Run the server: `uv run adminer-mcp`; debug with MCP Inspector: `npx @modelcontextprotocol/inspector uv run adminer-mcp`.
- Checks (all must pass before a commit):

  ```bash
  uv run ruff format --check src tests
  uv run ruff check src tests
  uv run mypy src tests          # strict
  uv run pytest                  # unit tests; integration tests run if Docker is up
  ```

## Test environment: Adminer in Docker

Tests never run against the production Adminer. `docker/compose.yml` ([RFC-0003](rfc/0003-multi-backend-tests-and-adminer-canary.md)):

| Service | Image | Purpose |
|---|---|---|
| `adminer` | `docker/adminer/Dockerfile`, target `native`: `php:8.4-apache` with `pgsql` and `mysqli`, and `adminer-6.3.1.php` from the GitHub release, checked by SHA-256 | Same version as on the server, at `http://127.0.0.1:8088/adminer.php` (`ADMINER_PORT`) |
| `adminer-pdo` | the same Dockerfile, target `pdo`: only `pdo_pgsql` and `pdo_mysql`, so Adminer has to use PDO | `http://127.0.0.1:8089/adminer.php` (`ADMINER_PDO_PORT`) |
| `postgres` | `${POSTGRES_IMAGE:-postgres:17}` | Server `postgres`, seed `docker/postgres/init.sql` |
| `mysql` | `${MYSQL_IMAGE:-mysql:8.4}` | Server `mysql`, seed `docker/mysql/init.sql` |
| `mariadb` | `${MARIADB_IMAGE:-mariadb:11.8}` | Server `mariadb`, the same seed |

```bash
docker compose -f docker/compose.yml up -d --build --wait                 # everything
MYSQL_IMAGE=mysql:8.0 docker compose -f docker/compose.yml up -d --build --wait adminer mysql
docker compose -f docker/compose.yml down -v                              # remove, including the data
```

The database servers are reachable only from the Adminer containers. A second copy of the environment (for example in another worktree) needs its own project name and ports: `docker compose -p my-copy -f docker/compose.yml up …` with `ADMINER_PORT` and `ADMINER_PDO_PORT`, and the tests with `IT_ADMINER_URL` and `IT_ADMINER_PDO_URL`.

Why not the official `adminer` image from Docker Hub: the version must match the server exactly (6.3.1), and the image may not have a current tag. The build args `ADMINER_VERSION` and `ADMINER_SHA256` select another release (the canary uses them).

The seeds contain the cases the parser must handle: NULL vs. empty string, multi-line text, HTML characters (`<i>NULL</i>` as text), Unicode with emoji, JSON, binary data (UTF-8 and not), high-precision decimals, `char`, time zones (PostgreSQL), arrays (PostgreSQL), `SET` (MySQL), links (e-mail, URL), a table with 1,500 rows, a view, two schemas (PostgreSQL) or two databases, a function that writes (for the read-only guard), and for MySQL a MyISAM table, a trigger that writes to it, and a procedure with two result sets. All values are fixed, so recorded fixtures do not change between recordings. Users:

| User | Password | Rights |
|---|---|---|
| `reader` | `reader-test-pw` | `SELECT` (MySQL also `EXECUTE`) |
| `writer` | `writer-test-pw` | `SELECT`, `INSERT`, `UPDATE`, `DELETE` (MySQL also `EXECUTE`) |
| `postgres` | `postgres-test-pw` | PostgreSQL superuser (DDL tests) |
| `root` | `root-test-pw` | MySQL/MariaDB root (DDL tests) |

The integration tests change data (they insert into the log tables). Recreate the environment with `down -v` for a clean state.

Each run makes failed logins on purpose (wrong-password tests, the `login_failed` fixture). Adminer blocks the IP address after 30 failed logins in 30 minutes, separately in each Adminer container, and the tests then fail with `LockedOutError`. When you run the suite many times in a row (for example over several server versions), recreate the Adminer containers: `docker compose -f docker/compose.yml up -d --force-recreate adminer adminer-pdo`. CI starts fresh containers in every job.

## Test layers

| Layer | What | How to run |
|---|---|---|
| Unit – parser | Saved HTML responses in `tests/fixtures/adminer-<version>/<backend>/` → expected results, for every version and backend | `uv run pytest tests/unit` |
| Unit – client | Login, relogin, CSRF retry, no retry after a failed login, lockout, logout, URL parameters – with `httpx.MockTransport` and the fixtures | same |
| Unit – safety | Table of SQL → category and decision, per dialect (see [sql-safety.md](sql-safety.md#tests)) | same |
| Unit – config, dialects | Profile loading and validation, keyring, quoting in metadata SQL | same |
| Integration | All tools against Adminer in Docker, through `AdminerService` and through an in-process MCP client; logout on shutdown. Shared scenarios in `test_contract.py`, driver-specific ones in `test_pgsql.py` and `test_mysql.py`; the differences between servers are in `backends.py` | `uv run pytest tests/integration` (skipped if Adminer is not reachable) |

Integration test variables:

| Variable | Default | Meaning |
|---|---|---|
| `IT_BACKENDS` | `pgsql,mysql,mariadb` | Backends to test. A selected backend whose server does not answer **fails** |
| `IT_ADMINER` | `native` | `native` or `pdo`: which Adminer container |
| `IT_ADMINER_URL`, `IT_ADMINER_PDO_URL` | ports 8088, 8089 | Adminer addresses |
| `IT_EXPECTED_SERVER_VERSION` | – | Prefix of the server version (`8.0`, `17`); checked when set |
| `ADMINER_EXPECTED_VERSION` | `6.3.1` | The Adminer version the tests expect; for an untested version, the tests ignore the "not tested" warning and check that it is there |
| `ADMINER_FIXTURE_DIRS` | all `tests/fixtures/adminer-*` | Comma-separated fixture directories for the unit tests |

Markers `pgsql`, `mysql` and `mariadb` select one backend: `uv run pytest tests/integration -m mysql`.

Fixtures are generated by `uv run python tests/fixtures/record.py [--backend …] [--version …] [--out …]` against the Docker environment, for the six backends `pgsql`, `pgsql-pdo`, `mysql`, `mysql-pdo`, `mariadb`, `mariadb-pdo`. It uses plain httpx, so the fixtures do not depend on the client under test. Never copy fixtures from production: they would contain data. Each item of the [markup checklist](adminer-protocol.md#parser-markup-dependencies-checklist-for-version-changes) has at least one fixture.

Not covered by automated tests: HTTP Basic auth in front of Adminer, the keyring with a real backend (`set-password`), the brute-force lockout of a real Adminer (needs 30 failed logins; the parser and client handle it from a modified fixture), SIGTERM handling of the stdio process (checked by hand), and a server with `sql_mode` `NO_BACKSLASH_ESCAPES` (the check needs a server-wide setting).

## CI and the version matrix

`.github/test-matrix.json` lists the server versions: every line that is supported upstream or left support less than 12 months ago ([ADR-0019](adr/0019-adminer-release-canary.md)). Review it when a line reaches its end of life (endoflife.date) or a new LTS line comes out.

- `.github/workflows/ci.yml` (push, PR): lint, types and unit tests on Python 3.12–3.14; integration tests for every server version with the native extensions, and with PDO for the entries marked `newest`. Each job starts one Adminer container and one database container.
- `.github/workflows/adminer-canary.yml` (Mondays 05:00 UTC, or by hand with a version): builds the newest Adminer release with the checksum from the GitHub release digest, records fixtures and runs the unit tests over the pinned and the new fixtures, runs the integration tests for every server version with both extensions, and uploads the new fixtures with a markup diff. A failure opens or updates the issue labeled `adminer-canary`; the next green run closes it. GitHub disables scheduled workflows after 60 days without repository activity; running the workflow by hand enables it again.

## New Adminer version

1. Run the canary by hand for the new version (Actions → Adminer canary → version). Its artifact contains the new fixtures and `structure.diff`.
2. Go through an RFC if behavior changes; otherwise a PR is enough.
3. Update `ADMINER_VERSION` and `ADMINER_SHA256` in `docker/adminer/Dockerfile` and `docker/compose.yml`, and the default of `ADMINER_EXPECTED_VERSION` in `tests/integration/backends.py`. Add the new fixtures as `tests/fixtures/adminer-X/` (from the artifact or `record.py --version X`) and review the diff.
4. Check the [markup checklist](adminer-protocol.md#parser-markup-dependencies-checklist-for-version-changes) against the diff of the Adminer sources (`git diff v6.3.1..vX -- adminer/sql.inc.php adminer/include/auth.inc.php adminer/include/connect.inc.php adminer/drivers/ …`).
5. Add the version to `TESTED_VERSIONS` in `client.py`.

## New driver

1. PRD (why, priority), and an RFC for drivers without SQL.
2. `dialects/<driver>.py` with metadata SQL (the output columns are fixed by `Dialect`), the function lists, the classifier data and the transaction properties; register it in `dialects/__init__.py`.
3. The PHP extension in both Adminer targets, a service in `docker/compose.yml` with the image as a variable, a seed, `record.py` backends and fixtures, a backend in `tests/integration/backends.py`, a driver test module, and the versions in `.github/test-matrix.json`.
4. Update [configuration.md](configuration.md) (supported drivers) and [tools.md](tools.md) if outputs differ.
