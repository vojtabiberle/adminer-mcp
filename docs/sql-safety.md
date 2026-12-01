# SQL safety

Decisions: [ADR-0004](adr/0004-no-transaction-wrapping.md), [ADR-0005](adr/0005-read-only-session-guard.md), [ADR-0006](adr/0006-sql-classifier-and-write-gate.md), [ADR-0007](adr/0007-ddl-separate-flag.md), [ADR-0016](adr/0016-mysql-non-transactional-tables.md). MySQL and MariaDB rules: [RFC-0002](rfc/0002-mysql-mariadb-dialect.md).

## Principle

Protection has three layers. None of them is enough alone:

1. **Privileges of the database user.** The only truly reliable layer. For production, a user with read-only privileges is recommended.
2. **Classifier in the MCP server** (`safety.py`). Decides before sending whether the SQL may pass through a given tool. It is a guard against agent mistakes, not a security boundary against an attacker.
3. **Read-only session** for `query` (ADR-0005). The database itself rejects a write, even if the classifier does not detect it (e.g. a write inside a user function).

## Statement categories

The classifier splits the SQL into statements with the sqlglot **tokenizer** of the profile dialect (it respects quotes, comments and `$$` quoting; comments and empty statements disappear). The category comes from the **leading keyword**; the sqlglot AST is used only for details: WHERE conditions, data-modifying CTEs, `SELECT … INTO`, `FOR UPDATE/SHARE`, and called functions. The reason: sqlglot misparses some statements (`START TRANSACTION` and `CLUSTER t` come back as an alias), and parses others only as a generic command (`EXPLAIN`, `SHOW`, `VACUUM`, `CALL`, `DO`). For `EXPLAIN`, the classifier tokenizes the rest again and classifies the inner statement.

Categories:

| Category | Examples | `query` | `execute` |
|---|---|---|---|
| `read` | `SELECT`, `WITH … SELECT` without data-modifying CTEs, `VALUES`, `TABLE t`, `SHOW`, `EXPLAIN` (without `ANALYZE` of a non-read statement) | yes | yes |
| `session` | `SET`/`RESET` of common parameters (`search_path`, `statement_timeout`, `work_mem`, …) | yes | yes |
| `session_privileged` | `SET ROLE`, `SET SESSION AUTHORIZATION`, `SET [default_]transaction_read_only`, `SET SESSION CHARACTERISTICS`, `SET TRANSACTION`, `RESET ALL`, `RESET` of these settings | no | yes |
| `lock` | `SELECT … FOR UPDATE/SHARE`, `LOCK TABLE` | no | yes |
| `transaction` | `BEGIN`, `START TRANSACTION`, `COMMIT`, `ROLLBACK`, `SAVEPOINT` | no | yes |
| `dml` | `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `SELECT … INTO`, `COPY … FROM`, CTEs with `INSERT/UPDATE/DELETE` | no | with `allow_write` |
| `ddl` | `CREATE`, `ALTER`, `DROP`, `TRUNCATE`, `COMMENT`, `GRANT`, `REVOKE`, `REINDEX`, `CLUSTER`, `VACUUM`, `ANALYZE`, `REFRESH MATERIALIZED VIEW`, `CALL`, `DO` | no | with `allow_write` and `allow_ddl` |
| `unknown` | any other leading keyword (`PREPARE`, `EXECUTE`, `LISTEN`, `NOTIFY`, `DECLARE`, `DISCARD`, …), `COPY … TO`, a `SELECT`/DML statement that sqlglot cannot parse | no | same as `ddl` |

`CALL` and `DO` are in `ddl` because they run arbitrary code. `EXECUTE` is `unknown` because a prepared statement can do anything.

Always rejected, in both tools: the psql meta-command `\connect` (use the `database` parameter) and `DELIMITER`; for MySQL also `USE`, any SQL that contains an executable comment `/*! … */` or `/*M! … */` (Adminer runs it, but the classifier cannot see it), and `--` followed by a tab or another control character (MySQL reads it as a comment, Adminer does not, so they would split the SQL differently).

The rules that differ per driver are data on the dialect (`dialects/*.py`); the logic is the same.

### MySQL and MariaDB

| Statement | Category | Why |
|---|---|---|
| `REPLACE` | `dml` | parsed like `INSERT` |
| `DESCRIBE`, `DESC`, `EXPLAIN <table>` | `read` | they describe a table |
| `EXPLAIN [FORMAT=…] [EXTENDED] [PARTITIONS] <statement>` | `read`; with `ANALYZE` the category of the statement | |
| MariaDB `ANALYZE [FORMAT=…] <statement>` | the category of the statement | it runs the statement; `ANALYZE TABLE` stays `ddl` |
| `HELP` | `read` | |
| `SHOW … WHERE <expression>` | `read`, with the functions of the expression checked | |
| `LOCK TABLES`, `UNLOCK TABLES`, `XA …`, `SET autocommit` | `transaction` | they commit an open transaction implicitly |
| `RESET …` | `unknown` | a server command (`RESET MASTER`, `RESET PERSIST`), not a setting reset |
| `SELECT … INTO OUTFILE/DUMPFILE` | `unknown` | writes a file on the database server |
| `SELECT … INTO @var` | `dml` | |
| `LOAD DATA`, `RENAME`, `OPTIMIZE`, `REPAIR`, `CHECK`, `CHECKSUM`, `FLUSH`, `PURGE`, `KILL`, `INSTALL`, `HANDLER`, `START`/`STOP REPLICA`, `SHUTDOWN`, … | `unknown` | |

`SET` is split into its assignments at top-level commas, every assignment is classified, and the strictest category wins. The values are parsed, so their functions are checked too.

| Assignment | Category |
|---|---|
| `@var = …`, other session variables | `session` |
| `NAMES`, `CHARACTER SET`, `CHARSET`, `character_set_*` with `utf8`, `utf8mb3`, `utf8mb4`, `latin1`, `ascii` or `binary` | `session` |
| the same with any other character set | `unknown`: in `gbk`, `big5`, `sjis`, `cp932` or `gb18030` a backslash can be the second byte of a character, so it stops escaping a quote and the server would run SQL that the classifier did not see |
| scope `GLOBAL`, `PERSIST`, `PERSIST_ONLY`, `@@global.…`, `@@persist.…` | `unknown` (a server-wide change) |
| `transaction_read_only`, `tx_read_only` in any form (`SESSION`, `LOCAL`, `@@`, `@@session.`), `TRANSACTION …`, `ROLE` | `session_privileged` |
| `autocommit` | `transaction` |
| `sql_mode` | `unknown` (it changes how the following SQL is parsed) |
| `PASSWORD`, `DEFAULT ROLE`, `RESOURCE GROUP`, `STATEMENT … FOR …` | `unknown` |

## Rules for the `query` tool

- All statements must be `read` or `session`. Otherwise `PolicyError` with the list of statements and categories and the hint "use `execute`".
- **Functions with side effects** in an otherwise read query are forbidden (best effort, list per dialect). For PostgreSQL: `pg_terminate_backend`, `pg_cancel_backend`, `pg_reload_conf`, `pg_rotate_logfile`, `pg_advisory_*lock*`, `pg_try_advisory_*lock*`, `nextval`, `setval`, `set_config`, `lo_*`, `dblink*`, `pg_read_*file`, `pg_ls_dir`, `pg_file_write`, `pg_switch_wal`, `pg_create_*_replication_slot`, `pg_drop_replication_slot`, `pg_sleep*`. For MySQL: `sleep`, `benchmark`, `get_lock`, `release_lock`, `release_all_locks`, `load_file`, `master_pos_wait`, `source_pos_wait`, `wait_for_executed_gtid_set`, `wait_until_sql_thread_after_gtids`, `nextval`, `setval`, `sys_exec`, `sys_eval`.
- `EXPLAIN ANALYZE` passes only if the inner statement is `read`.
- The read-only prelude (ADR-0005) is prepended to the SQL: `SET default_transaction_read_only = on;` (PostgreSQL) or `SET SESSION TRANSACTION READ ONLY;` (MySQL). Statements that would turn it off (`SET … transaction_read_only` in any form, `SET SESSION CHARACTERISTICS`, `SET [SESSION] TRANSACTION`, `RESET ALL`) are rejected. `SET GLOBAL` is rejected too: MySQL runs it even in a read-only session.

## Rules for the `execute` tool

- The profile must have `allow_write = true`, otherwise `PolicyError` ("profile X is read only").
- `ddl` and `unknown` statements need `allow_ddl = true` in addition to `allow_write` (ADR-0007). Otherwise `PolicyError` ("profile X does not allow DDL").
- **UPDATE/DELETE without a restriction** (for each `UPDATE` and `DELETE`, also inside CTEs):
  - `WHERE` is missing, or
  - after simplification (`sqlglot.optimizer.simplify`) `WHERE` evaluates to a constant true (`1=1`, `TRUE`, `1`, `'a'='a'`, `NOT FALSE`),
  - → `PolicyError`, unless the call has `allow_full_table = true`. The error contains the table name and the advice to add a condition.
  - `UPDATE … FROM` and `DELETE … USING` follow the same rule: WHERE decides.
  - Also applies to MySQL `UPDATE … LIMIT n` without WHERE.
- `TRUNCATE` is `ddl` and also requires `allow_full_table = true`.
- Multiple statements in one call are allowed. Each is checked separately, and the strictest result decides.
- **`atomic` and `dry_run`** ([RFC-0001](rfc/0001-transactions-within-one-request.md)):
  - cannot be combined;
  - reject `transaction` statements (`BEGIN`, `COMMIT`, `END`, `ROLLBACK`, `SAVEPOINT`, `RELEASE`, …): an inner `COMMIT` would end the block early, and in a dry run it would save the changes;
  - reject DDL in dialects without transactional DDL (PostgreSQL has it, MySQL does not), and in MySQL the statements that commit implicitly (`LOCK TABLES`, `UNLOCK TABLES`, `SET autocommit`, `XA`);
  - MySQL: check the storage engine of every table that a statement writes, in one extra read-only request, and reject the call before anything runs if a table uses an engine that does not roll back (anything but InnoDB, NDB, MyRocks, TokuDB), is a view, or is not found. Tables with triggers get a warning: triggers can write to other tables (MySQL shows triggers only to users with the `TRIGGER` privilege). After a `dry_run`, warning 1196 on the `ROLLBACK` sets the outcome `rollback_incomplete` (ADR-0016);
  - `dry_run` also rejects functions whose effects a rollback does not undo. For PostgreSQL: `nextval`, `setval`, `dblink*`, `pg_terminate_backend`, `pg_cancel_backend`, `pg_advisory_lock*`, `pg_try_advisory_lock*`, `pg_file_write`. Side effects inside triggers or `DO` blocks cannot be detected;
  - `dry_run` keeps all other rules, including the WHERE guard: a full-table dry run still locks and processes the whole table.
- Without `atomic`/`dry_run`, a `BEGIN` without a later `COMMIT`/`ROLLBACK` is allowed, but the result warns that Adminer will roll the transaction back ([ADR-0012](adr/0012-report-adminer-rollback.md)).

Tautology detection is best effort. Constants that the databases read as true are detected (`1`, `-1`, `TRUE`, `'1'`, `'2abc'` in MySQL, `'yes'` in PostgreSQL), but `WHERE id = id` or `WHERE id IS NULL OR id IS NOT NULL` may not be. The goal is to catch the most common mistake (a forgotten WHERE), not to prove that the condition restricts something.

## Statement splitting must match Adminer

The classifier splits SQL with sqlglot; Adminer uses its own parser (see [adminer-protocol.md](adminer-protocol.md#processing)). If the splits differed, the classifier could check different statements than the ones Adminer runs. Therefore:

- `query` rejects SQL that sqlglot cannot parse (category `unknown`).
- `DELIMITER` and `\connect` are always rejected; `COPY` is never a read, so `query` rejects it.
- After execution, the number of statements from the classifier is compared with the number of `pre[id^=sql-]` blocks in the response. A difference is returned as a warning and logged. For `query`, it signals a classifier bug that must be fixed.
- MySQL: executable comments (`/*! … */`) are rejected, because Adminer runs them and sqlglot drops them. With the server `sql_mode` `NO_BACKSLASH_ESCAPES` or `ANSI_QUOTES` (also part of `ANSI` and other combined modes), Adminer or the server read strings with backslashes differently from sqlglot, so SQL with a backslash is rejected on such servers (the MCP server reads `sql_mode` once per session, ADR-0015). `SET sql_mode` is `unknown` for the same reason.
- If a statement that is not `CALL` returns several results, the server ran SQL that the classifier did not see as a statement; the result gets a warning and the event is logged.

## What the MCP server does not do

- **It does not wrap queries in transactions by default** (ADR-0004). Only an explicit `atomic` or `dry_run` adds `BEGIN` and `COMMIT`/`ROLLBACK`. In addition, Adminer itself calls `ROLLBACK` at the end of every request, so no transaction can stay open between calls.
- It does not find out the number of affected rows in advance on its own. Use `dry_run` to see it before a real run.
- It does not prevent reading sensitive data. That is a matter of database user privileges.

## Tests

The classifier has table-driven unit tests: input SQL, dialect, expected category, and decision for `query`, `execute`, and `execute` with `allow_full_table`. Each bypass found is added as a regression case.
