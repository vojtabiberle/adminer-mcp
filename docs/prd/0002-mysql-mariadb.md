# PRD-0002: MySQL and MariaDB support

- **Status:** Implemented
- **Author:** Vojtěch Biberle
- **Date:** 2026-12-01
- **Related:** RFC-0002, RFC-0003, ADR-0009, ADR-0015 to ADR-0019

## Problem

The MVP supports only PostgreSQL (driver `pgsql`). Many databases that are reachable only through Adminer are MySQL or MariaDB (Adminer driver `server`, the Adminer default). For these, the tools return "driver 'server' is not supported yet".

Adminer has no API, and a new Adminer release comes out about every two weeks (6.1.2 → 6.3.1 in October and November 2026). Today nothing tells us when a new release breaks the HTML parser or the login flow. We find out only when the real server is upgraded.

## Goals

- All tools work against MySQL and MariaDB through Adminer with the same tool contract as PostgreSQL. Differences are documented, not hidden.
- The safety layers (classifier, read-only session, WHERE guard, DDL gate, `atomic`, `dry_run`) give the same guarantees on MySQL as on PostgreSQL. Where MySQL cannot give a guarantee, the tool rejects the request or warns. It never pretends.
- Integration tests run the same tool scenarios against PostgreSQL, MySQL and MariaDB.
- A scheduled CI job runs the whole test suite against the newest Adminer release and reports a failure before the real server is upgraded.

## Out of scope

- Other drivers (SQLite, MS SQL, Oracle, plugin drivers).
- `DELIMITER` and stored programs with `BEGIN … END` bodies (`CREATE PROCEDURE`, `CREATE TRIGGER`, …). `DELIMITER` stays rejected (docs/sql-safety.md), so these cannot be created through `execute`. A later PRD can add it.
- Server versions outside the test matrix (R11). The minimum is MySQL 8.0, MariaDB 10.6 and PostgreSQL 14: the oldest lines that left upstream support less than 12 months ago (ADR-0019).
- Automatic fixes when a new Adminer version breaks something. The canary only reports.

## Requirements

| ID | Requirement | Priority |
|---|---|---|
| R1 | Profiles with `driver = "server"` (aliases `mysql`, `mariadb`) work with all tools | Must |
| R2 | `query` runs in a read-only session (`SET SESSION TRANSACTION READ ONLY`). A write inside a function fails with a database error | Must |
| R3 | The classifier knows MySQL syntax. `query` rejects anything that changes data, server state or the read-only guard. This includes `SET GLOBAL`, `SET @@session.transaction_read_only`, `SET` with several assignments, `RESET MASTER`, `SET PASSWORD`, `SET STATEMENT … FOR`, `USE`, `LOAD DATA`, `SELECT … INTO OUTFILE`, `REPLACE`, `/*! … */` executable comments, and MySQL side-effect functions (`SLEEP`, `GET_LOCK`, `LOAD_FILE`, …) | Must |
| R4 | MySQL read statements pass `query`: `SHOW`, `DESCRIBE`/`DESC`, `EXPLAIN [FORMAT=…]`, `EXPLAIN <table>`, `TABLE`, `VALUES ROW(…)`, `HELP` | Must |
| R5 | `list_databases`, `list_tables`, `describe_table` and `explain` return the same output shape as for PostgreSQL. `list_schemas` and the `schema` parameter return "driver has no schemas" | Must |
| R6 | `explain(analyze=true)` works on MySQL 8.0.18+ (`EXPLAIN ANALYZE`) and MariaDB (`ANALYZE <statement>`) | Should |
| R7 | Database warnings (`SHOW WARNINGS`, which Adminer prints for every MySQL statement) appear in the statement `warnings` and never replace the result | Must |
| R8 | `atomic` and `dry_run` never claim "nothing was saved" when a non-transactional table (MyISAM, MEMORY, Aria, …) was changed. See ADR-0016 for how | Must |
| R9 | `execute` reports the `rolled_back_by_adminer` outcome for MySQL too, although Adminer prints no `ROLLBACK -- Adminer` marker for this driver (ADR-0017) | Must |
| R10 | `adminer-mcp check` works for MySQL and MariaDB | Must |
| R11 | Integration tests run the shared tool scenarios, plus driver-specific tests, against every LTS line that is supported upstream or left support less than 12 months ago. Initial matrix: PostgreSQL 14–18, MySQL 8.0 and 8.4, MariaDB 10.6, 10.11, 11.4 and 11.8 (ADR-0019) | Must |
| R12 | Saved HTML fixtures for MySQL, and parser unit tests over them | Must |
| R13 | A weekly CI job (also started by hand) runs unit tests, fixture-based parser tests and all integration tests against the newest Adminer release, and opens or updates a GitHub issue when they fail (ADR-0019) | Must |
| R14 | The same job can run against a chosen Adminer version, to check an upgrade before it happens | Should |
| R15 | `list_tables` and `describe_table` also return the storage engine for MySQL | Could |
| R16 | Both PHP extensions that Adminer can use for MySQL work: `MySQLi` and `PDO_MySQL`. Each has its own Adminer test container. The PDO container also has `PDO_PgSQL`, so PostgreSQL through PDO is tested too | Must |

## User scenarios

1. The agent explores a MySQL database: `list_profiles` → `list_databases(profile="shop")` → `list_tables(profile="shop", database="shop")` → `describe_table(table="orders", profile="shop", database="shop")`.
2. The agent runs `query(sql="SELECT status, COUNT(*) FROM orders GROUP BY status", database="shop")` and gets rows. A cast warning shows up in the statement `warnings`, and the rows are still there.
3. The agent sends `query(sql="SET @@session.transaction_read_only = 0; SELECT archive()")` → `PolicyError`, nothing is sent.
4. The agent runs `execute(sql="UPDATE orders SET status='paid' WHERE id=42", dry_run=true)` on an InnoDB table → `dry_run_rolled_back`, the row is unchanged. On a MyISAM table, the request is rejected before anything runs (ADR-0016).
5. Adminer 6.4.0 is released. The weekly canary fails because a CSS class changed. A GitHub issue names the failing tests and the version. The user knows before the real server is upgraded.

## Acceptance criteria

- [ ] Integration tests for all tools pass against Adminer 6.3.1 for every server version in the matrix, and for MySQL and MariaDB with both `MySQLi` and `PDO_MySQL`.
- [ ] NULL, empty string, multi-line text, HTML characters, Unicode including emoji, JSON, `DECIMAL(30,10)` and non-UTF-8 `BLOB` come back unchanged from MySQL and MariaDB.
- [ ] A statement with a database warning returns its result rows and the warning text.
- [ ] Each bypass from R3 has a unit test (`query` rejects it) and the read-only guard has an integration test (a write inside a function fails, including a write to a MyISAM table).
- [ ] `execute` with `BEGIN` and without `COMMIT` on MySQL reports `rolled_back_by_adminer` and nothing is saved.
- [ ] `dry_run` and `atomic` on a MyISAM table never report that nothing was saved while the change stays in the table.
- [ ] A wrong MySQL password causes exactly one login attempt and the error "Access denied for user …".
- [ ] The canary workflow runs on a schedule and by hand, resolves the newest Adminer release and checks its SHA-256 against the GitHub release digest. A forced failure opens an issue.

## Decisions

Resolved on 2026-12-01:

1. The real servers can run MySQL or MariaDB, behind Adminer with `MySQLi` or `PDO_MySQL`. Both extensions are supported and tested (R16).
2. ADR-0016: option B, check the engine before the run.
3. ADR-0019: a canary failure opens or updates a GitHub issue.
4. The test matrix includes older LTS lines of all three servers, PostgreSQL included. CI gets bigger, and stability is worth it (R11, ADR-0019).

## Implementation status

Implemented on branch `vb/razorbill` (2026-12-01), with RFC-0002 and RFC-0003.

- R1–R14, R16: implemented and covered by unit and integration tests. The integration tests pass for PostgreSQL 14–19, MySQL 8.0, 8.4 and 9.7, and MariaDB 10.6, 10.11, 11.4, 11.8 and 12.3, each with the native extension and with PDO (checked locally; CI runs the same matrix).
- R15 (Could): implemented (`engine` in `list_tables` and `describe_table`).
- The version matrix follows the rule of ADR-0019. Applied on 2026-12-01, it also contains MySQL 9.7 LTS, MariaDB 12.3 LTS and PostgreSQL 19, which the first list in R11 missed.
- Not covered by automated tests: a server with `sql_mode` `NO_BACKSLASH_ESCAPES`, and the canary workflow itself (it needs GitHub; run it by hand after the merge).
