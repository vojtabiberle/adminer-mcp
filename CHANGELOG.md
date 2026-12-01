# Changelog

All notable changes to this project are documented in this file. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] – 2026-12-01

MySQL and MariaDB support (PRD-0002, RFC-0002, RFC-0003).

### Added

- MySQL and MariaDB through the Adminer driver `server` (aliases `mysql`, `mariadb`), with Adminer using `MySQLi` or `PDO_MySQL` (ADR-0015).
- MySQL rules in the SQL classifier: `SET` is checked per assignment (`SET GLOBAL`, `@@session.transaction_read_only`, `autocommit`, `sql_mode`, `SET STATEMENT … FOR`, `SET PASSWORD`), `RESET`, `USE`, `LOAD DATA`, `SELECT … INTO OUTFILE`, `REPLACE`, `DESCRIBE`/`EXPLAIN <table>`, `EXPLAIN FORMAT=…`, `SHOW … WHERE`, MariaDB `ANALYZE <statement>`, and MySQL side-effect functions. A character set other than `utf8`/`utf8mb4`/`latin1`/`ascii` (where a backslash could stop escaping a quote) needs `allow_ddl`. Executable comments (`/*! … */`) and `--` followed by a tab are always rejected, and SQL with a backslash is rejected on servers with `sql_mode` `NO_BACKSLASH_ESCAPES` or `ANSI_QUOTES`.
- `atomic` and `dry_run` on MySQL check the storage engine of every target table first; a `dry_run` whose rollback was incomplete reports the outcome `rollback_incomplete` (ADR-0016).
- The outcome `rolled_back_by_adminer` is inferred where Adminer prints no rollback marker (MySQLi), from the MySQL implicit-commit rules and `autocommit` (ADR-0017).
- `describe_table` returns `engine` and `columns[].extra`; `list_tables` returns `engine` (ADR-0018).
- `adminer-mcp check` prints the server version and, for MySQL, the `sql_mode`.
- Tests: fixtures per Adminer version and backend, integration tests against PostgreSQL 14–19, MySQL 8.0–9.7 and MariaDB 10.6–12.3 with native and PDO extensions, and a weekly canary against the newest Adminer release (ADR-0019).

### Fixed

- MySQL statement warnings (`SHOW WARNINGS`, printed by Adminer as a table) no longer replace the statement result; they go to the statement `warnings`.
- A statement with several results (MySQL `CALL`) returns the first result set and a warning, instead of the last outcome.
- `WHERE -1` and `WHERE '1'` count as an always-true condition for the full-table guard.

### Changed

- For drivers without schemas (MySQL), the `schema` fields hold the database name, `list_tables` needs a database, and `database.table` is accepted by `describe_table` (ADR-0018).

## [0.1.0] – 2026-11-26

First version (PRD-0001, RFC-0001).

### Added

- MCP server on stdio with the tools `list_profiles`, `list_databases`, `list_schemas`, `list_tables`, `describe_table`, `query`, `explain`, `reconnect` and `execute`.
- Adminer 6.3.1 support with the PostgreSQL driver (`pgsql`).
- Multiple profiles in `~/.config/adminer-mcp/profiles.toml` or from `ADMINER_*` environment variables; passwords from the keyring or environment variables.
- SQL classifier: `query` accepts only reads; `execute` needs `allow_write`, DDL needs `allow_ddl`, and `UPDATE`/`DELETE` without a restricting `WHERE` needs `allow_full_table`.
- Read-only database session for `query`.
- `execute` modes `atomic` and `dry_run`, and a report of the automatic Adminer rollback.
- Automatic new login after an expired session; no retry after a failed login.
- Logout from Adminer on shutdown (stdin closed, SIGTERM, SIGINT).
- CLI commands `set-password` and `check`.
