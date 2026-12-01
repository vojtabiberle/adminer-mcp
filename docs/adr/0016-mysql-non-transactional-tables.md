# ADR-0016: `atomic` and `dry_run` with non-transactional MySQL tables

- **Status:** Accepted
- **Date:** 2026-12-01
- **Related:** PRD-0002, RFC-0002, ADR-0013, ADR-0014

## Context

ADR-0013 and ADR-0014 promise that `atomic` saves all or nothing, and that `dry_run` saves nothing. In MySQL and MariaDB this depends on the storage engine of each table that is changed:

- InnoDB (and NDB, MyRocks, TokuDB) roll back.
- MyISAM, MEMORY, ARCHIVE, CSV and Aria do not roll back. A `ROLLBACK` keeps their changes.

The spike (RFC-0002, T1, T2) shows:

- `BEGIN; INSERT INTO myisam_table …; ROLLBACK` keeps the rows. The `ROLLBACK` statement gets warning 1196 "Some non-transactional changed tables couldn't be rolled back", and Adminer prints it.
- When a statement fails in an `atomic` block, the final rollback is done by Adminer through the MySQLi API. Its warnings are never printed, so a partial change cannot be detected afterwards.
- Triggers and stored functions can change other tables, whose engine the SQL text does not show.

DDL commits implicitly in MySQL, so `atomic` and `dry_run` already reject it (`transactional_ddl = False`).

## Decision

Option **B**:

1. **Check before the run.** For `atomic` and `dry_run`, the service collects the target tables of every DML statement from the sqlglot AST (`INSERT`, `REPLACE`, `UPDATE`, `DELETE`, also multi-table forms). Then it reads `engine`, `table_type` and the presence of triggers from `information_schema` in one extra read-only request. The request is rejected before anything runs if a target:
   - has an engine outside the allowlist `InnoDB`, `ndbcluster`, `RocksDB`, `TokuDB`,
   - is a view (the engines of the base tables are not checked), or
   - is not found (the engine cannot be checked).

   The error names the table and its engine, and suggests `execute` without `atomic`/`dry_run`.
2. **Warn about what the check cannot see.** If a target table has triggers, the result warns that triggers and functions can change tables that were not checked.
3. **Check after a `dry_run`.** The service reads the warnings of the `ROLLBACK` that it added before it removes that statement. Warning 1196 sets the outcome `rollback_incomplete` (a new value), and a warning says that some changes were saved.

## Alternatives considered

- **A: Disable `atomic` and `dry_run` for MySQL** – safe and simple, but it removes both features for the common all-InnoDB case. The agent would lose the safe preview of a write.
- **C: Enable both without a check, and only document the risk** – a `dry_run` on a MyISAM table would really change production data. The 1196 warning comes only after the change is saved.
- **Run the check inside the same request** (a scalar subquery over `information_schema` that fails with error 1242 when a bad table exists, so that `error_stops` stops before the agent SQL) – saves one request and has no time gap, but it is obscure. The time gap between check and run does not matter, because engines rarely change.
- **Parse trigger bodies and check their tables** – a lot of work for a rare case. The warning in point 2 and the check in point 3 cover it well enough.

## Consequences

- `atomic` and `dry_run` on MySQL cost one extra request.
- Writes through views cannot use `atomic` or `dry_run`.
- `transaction.outcome` gets the value `rollback_incomplete` (tools.md). It can appear only for drivers with non-transactional engines.
- A failed `atomic` block whose trigger changed a MyISAM table can still keep a partial change without any signal (T2). The tool description says so.
