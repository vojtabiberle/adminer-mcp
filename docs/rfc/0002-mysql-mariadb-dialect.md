# RFC-0002: MySQL and MariaDB dialect

- **Status:** Implemented
- **Author:** Vojtěch Biberle
- **Date:** 2026-12-01
- **Follows:** PRD-0002
- **Resulting ADRs:** ADR-0015, ADR-0016, ADR-0017, ADR-0018

## Summary

Add the dialect for the Adminer driver `server` (MySQL and MariaDB). The client and the HTML protocol stay the same. The changes are: dialect rules in the classifier, a parser fix for MySQL warnings, a different way to detect Adminer's final rollback, a check of table engines before `atomic` and `dry_run`, and metadata SQL over `information_schema`. Test environment and CI are in RFC-0003.

## Motivation

See PRD-0002. ADR-0009 planned a new driver as an isolated change (module, Docker service, fixtures). The analysis below shows that this is not enough for MySQL. Using the PostgreSQL classifier with `sqlglot_dialect = "mysql"` would open several ways around the safety rules, and the parser would return wrong results.

## Findings

Sources: the Adminer `v6.3.1` source code (`adminer/sql.inc.php`, `adminer/drivers/mysql.inc.php`), and a spike against Adminer 6.3.1 (`php:8.4-apache` + `mysqli`), MySQL 8.4.13 and MariaDB 11.4.14 on 2026-12-01. Every point below was checked on both servers.

### Adminer protocol

| # | Finding | Consequence |
|---|---|---|
| F1 | The URL is `?server={host}&username=…&db=…`. There is no `ns` and no redirect for a missing schema. `client._params` already handles this | No client change |
| F2 | Login with `caching_sha2_password` (MySQL 8.4 default) works over `mysqli` without TLS. A wrong password returns 403 with the login form and `div.error` "Access denied for user 'x'@'host' (using password: YES)" | No client change |
| F3 | Adminer runs `SET sql_quote_show_create = 1, autocommit = 1` and `SET NAMES utf8mb4` after connecting. Emoji come back correctly | — |
| F4 | **For every statement, Adminer runs `SHOW WARNINGS` and prints the result as a `table.nowrap` inside `div#warnings-N`.** The current parser takes this table as the statement result. Example: `SELECT CAST('abc' AS SIGNED)` returns the warning table instead of the row. A `ROLLBACK` with warning 1196 turns from "affected" into a result set | Parser bug, must be fixed (R7) |
| F5 | **`Db::inTransaction()` of the MySQLi driver always returns `false`.** Adminer calls `rollback()` at the end of every request, but never prints `ROLLBACK -- Adminer`. `BEGIN; INSERT …` without `COMMIT` is rolled back silently | ADR-0012 detection does not work (ADR-0017) |
| F6 | **Adminer executes `/*! … */` and `/*M! … */` comments** (`sql.inc.php`: a comment-only statement counts as executable if it matches `~/\*M?!~`). sqlglot drops them as comments. `SELECT 1; /*!50000 DELETE FROM t */` is one statement for the classifier and two for Adminer | Must be rejected (R3) |
| F7 | The line comment is `#` or `-- ` (with a space). sqlglot (`mysql`) splits `UPDATE … WHERE id=1--1; DELETE FROM t` the same way as Adminer | No change |
| F8 | Adminer splits strings with backslash escapes unless the server `sql_mode` contains `NO_BACKSLASH_ESCAPES` (`hasCStyleEscapes`). sqlglot always uses backslash escapes. With that mode, the splits can differ | Check `sql_mode` (see below) |
| F9 | Adminer splits `CREATE FUNCTION … BEGIN …; … END` at every `;`. Compound bodies need `DELIMITER`, which the MCP server rejects | Documented limitation (PRD-0002 out of scope) |
| F10 | Error messages: `p.error` "Error in query (1146): Table 'app.nope' doesn't exist". The `(errno)` prefix is already removed by the parser | No change |
| F11 | Column types in `th[title]` are Adminer type names: `bigint`, `varchar`, `text`, `blob`, `decimal`, `json` (MySQL), `text` for JSON (MariaDB), `char` for `SET`/`ENUM`. Non-UTF-8 `BLOB` is `<i>N bytes</i>` as in PostgreSQL | Document in tools.md |
| F12 | The automatic EXPLAIN of a `SELECT` runs on a second connection without the read-only prelude. A `SELECT` that calls a writing function (also `DETERMINISTIC`, also in `WHERE` and in a derived table) fails on the first connection, and Adminer then runs no EXPLAIN. No write happened in the spike | No change |

### PDO_MySQL

Adminer uses `MySQLi` when it is loaded, otherwise `PDO_MySQL` (`adminer/drivers/mysql.inc.php`). Both are supported (PRD-0002 R16). The spike tested only `MySQLi`. The source shows these differences, which the PDO test container must confirm:

| # | Finding | Consequence |
|---|---|---|
| P1 | `PdoDb::inTransaction()` asks the connection ("PDO_PgSQL, PDO_MySQL and PDO_SQLite ask the connection"), so Adminer probably **prints** `ROLLBACK -- Adminer` with PDO_MySQL | ADR-0017: the marker wins when present; tests expect the marker for PDO and the inference for MySQLi |
| P2 | "PDO_MySQL doesn't support orgtable", and `typeName` maps the upper-case PDO names. PDO "can't tell text from blob, varchar from varbinary and char from binary" | `columns[].table` can be `null` and types less precise. Binary detection (`<i>N bytes</i>`) must be checked |
| P3 | `select_db()` runs `USE db`, and the DSN uses `charset=utf8` followed by `SET NAMES` | Emoji must be checked |
| P4 | `MYSQL_ATTR_LOCAL_INFILE` is off; multi-statements stay on outside the select page | No change |

The backend spec in RFC-0003 holds the expected values per extension where they differ.

### Read-only guard

| # | Finding |
|---|---|
| G1 | `SET SESSION TRANSACTION READ ONLY;` works on both servers. A write inside a function fails with "Cannot execute statement in a READ ONLY transaction", also for a MyISAM table, and `CREATE TABLE` fails too |
| G2 | **`SET @@session.transaction_read_only = 0` turns the guard off** in the same request, and the write then works. The current classifier puts it in `session` (first word `@`), so `query` would allow it. The same happens with `SET @a = 1, SESSION transaction_read_only = 0` (the classifier reads only the first assignment) |
| G3 | **`SET GLOBAL …` works inside the read-only session.** The classifier puts it in `session`, so `query` would allow `SET GLOBAL read_only = 1` and similar statements |
| G4 | The classifier puts `RESET MASTER`, `SET PASSWORD = …` and `SET STATEMENT … FOR DELETE FROM t` in `session`. The last one also gets around the WHERE guard and the DDL gate in `execute` |

### Transactions

| # | Finding |
|---|---|
| T1 | `BEGIN; INSERT INTO myisam_table …; ROLLBACK` keeps the rows. The `ROLLBACK` statement gets warning 1196 "Some non-transactional changed tables couldn't be rolled back" in `div#warnings-N` |
| T2 | The final `rollback()` that Adminer itself makes goes through the MySQLi API, so its warnings are never printed. A failed `atomic` block that changed a MyISAM table cannot be detected afterwards |
| T3 | DDL, `LOCK TABLES`, `UNLOCK TABLES`, `SET autocommit = 1`, `START TRANSACTION` and `LOAD DATA` commit an open transaction implicitly (MySQL manual, "Statements That Cause an Implicit Commit") |

### EXPLAIN and flavor

| # | Finding |
|---|---|
| E1 | MySQL 8.4: `EXPLAIN ANALYZE <select>` works (one `EXPLAIN` column, tree text). MariaDB 11.4: `EXPLAIN ANALYZE` is a syntax error; `ANALYZE <statement>` works (tabular, with `r_rows`) and **runs the statement**, also for `UPDATE`/`DELETE` |
| E2 | Adminer knows the flavor (`$connection->flavor`) but prints it only as text in the breadcrumb. `SELECT VERSION()` contains `MariaDB` for MariaDB |

### Metadata

`information_schema` gives everything on both servers. Validated SQL (both servers, user with `SELECT` on one database) is in [Metadata SQL](#metadata-sql). Differences: `COLUMN_TYPE` is `bigint` on MySQL and `bigint(20)` on MariaDB. `COLUMN_DEFAULT` is the raw value on MySQL (`new`, `NULL` → SQL NULL) and an SQL expression on MariaDB (`'new'`, the text `NULL` for no default). Views have the comment `VIEW`. `SHOW DATABASES` for a limited user lists only granted databases plus `information_schema` (and `performance_schema` on MySQL).

## Proposal

### 1. `dialects/mysql.py` – `MySqlDialect`

| Member | Value |
|---|---|
| `adminer_driver` | `server` |
| `sqlglot_dialect` | `mysql` |
| `supports_schemas` | `False` |
| `transactional_ddl` | `False` (`atomic` and `dry_run` reject DDL, existing rule) |
| `supports_dry_run` | `True`, with the engine check from ADR-0016 (option B) |
| `adminer_reports_rollback` (new) | `False` (ADR-0017) |
| `read_only_prelude()` | `SET SESSION TRANSACTION READ ONLY;` |
| `side_effect_functions` | `sleep`, `benchmark`, `get_lock`, `release_lock`, `release_all_locks`, `load_file`, `master_pos_wait`, `source_pos_wait`, `wait_for_executed_gtid_set`, `wait_until_sql_thread_after_gtids`, `nextval`, `setval`, `sys_exec`, `sys_eval` |
| `non_rollbackable_functions` | `get_lock`, `release_lock`, `release_all_locks`, `nextval`, `setval`, `sys_exec`, `sys_eval` |
| `guarded_settings` | `transaction_read_only`, `tx_read_only` |
| `quote_literal()` | doubles `'` **and** `\` (safe with and without `NO_BACKSLASH_ESCAPES`) |
| `sql_server_info()` (new, all dialects) | `SELECT DATABASE(), CURRENT_USER(), VERSION(), @@SESSION.sql_mode`. PostgreSQL: `SELECT current_database(), current_user, version(), NULL`. Used by `adminer-mcp check` (replaces the PostgreSQL SQL in `cli.py`) and by the server info below |
| `sql_explain(sql, analyze, flavor)` | `EXPLAIN …`; with `analyze`: `EXPLAIN ANALYZE …` for MySQL, `ANALYZE …` for MariaDB |

The flavor (`mysql`/`mariadb`) and `sql_mode` come from `sql_server_info()`, cached per login session, and fetched only when needed: for `explain(analyze=true)` and for SQL that contains a backslash (ADR-0015).

### 2. Classifier (`safety.py`)

The dialect provides data, and `safety.py` keeps the logic. New dialect members: extra keyword categories, keywords that are always rejected, EXPLAIN synonyms, the `SET` syntax (`postgres` or `mysql`), and patterns that are always rejected. To avoid an import cycle, `Category` moves to its own module.

MySQL rules:

| Statement | Category | Note |
|---|---|---|
| SQL containing `/*!` or `/*M!` | rejected always | F6. Plain text search, so it also rejects these characters inside a string literal (conservative) |
| SQL containing `\` when the server `sql_mode` has `NO_BACKSLASH_ESCAPES` | rejected always | F8 |
| `USE …` | rejected always | "use the database parameter", like `\connect` |
| `DELIMITER` | rejected always | existing rule |
| `REPLACE` | `dml` | parsed like `INSERT` |
| `DESCRIBE`, `DESC`, `EXPLAIN` | as `EXPLAIN` | `EXPLAIN <table>` and `DESCRIBE <table>` are `read`; the options `FORMAT=…`, `EXTENDED`, `PARTITIONS` are skipped; `EXPLAIN ANALYZE` gets the category of the inner statement (existing rule) |
| `ANALYZE <SELECT/INSERT/UPDATE/DELETE/REPLACE/WITH…>` | category of the inner statement | MariaDB, E1. `ANALYZE TABLE` stays `ddl` |
| `HELP` | `read` | |
| `SELECT … INTO OUTFILE / DUMPFILE` | `unknown` | writes a file on the database server. The note says so (today the result is only "could not be parsed") |
| `SELECT … INTO @var` | `dml` | existing rule; the note must not say "creates a table" |
| `LOCK TABLES`, `UNLOCK TABLES`, `XA …`, `SET autocommit` | `transaction` | they commit implicitly (T3), so `query`, `atomic` and `dry_run` reject them |
| `RESET …` | `unknown` | MySQL `RESET` is a server command (`RESET MASTER`, `RESET PERSIST`, …), not a setting reset |
| `LOAD DATA/XML`, `RENAME`, `OPTIMIZE`, `REPAIR`, `CHECK`, `CHECKSUM`, `FLUSH`, `PURGE`, `KILL`, `INSTALL`, `UNINSTALL`, `HANDLER`, `CACHE INDEX`, `LOAD INDEX`, `BINLOG`, `CHANGE`, `STOP`, `START` (not `TRANSACTION`), `SHUTDOWN`, `RESTART`, `CLONE`, `IMPORT TABLE` | `unknown` | already `unknown` today; listed so that tests pin them |

`SET` in MySQL syntax: the assignments are split at top-level commas, each one is classified, and the strictest category wins. Each assignment is parsed with sqlglot, so functions in the values are checked too (`SET @x = GET_LOCK('a', 10)`).

| Assignment | Category |
|---|---|
| `@user_var = …` | `session` |
| `NAMES …`, `CHARACTER SET …`, `CHARSET …`, other session variables | `session` |
| scope `GLOBAL`, `PERSIST`, `PERSIST_ONLY`, `@@global.`, `@@persist.`, `@@persist_only.` | `unknown` |
| `transaction_read_only`, `tx_read_only` in any form (`SESSION`, `LOCAL`, `@@`, `@@session.`, `@@local.`), and `TRANSACTION …` | `session_privileged` |
| `autocommit` | `transaction` |
| `sql_mode` | `unknown`: a statement that changes `sql_mode` can change how the next statements are parsed (F8) |
| `ROLE` | `session_privileged` (existing) |
| `PASSWORD`, `DEFAULT ROLE`, `RESOURCE GROUP`, `STATEMENT … FOR …` | `unknown` |

### 3. Parser

- A `table` inside `div[id^="warnings-"]` is not a result. The warnings table is turned into text lines `Warning 1292: Truncated incorrect INTEGER value: 'abc'`, which go into `Statement.warnings`. PostgreSQL notices are plain text and stay as they are.
- A new markup dependency goes into the checklist in adminer-protocol.md: `div[id^=warnings-] table.nowrap` (MySQL).
- If one statement gets more than one outcome (for example `CALL` of a procedure that returns result sets), the parser keeps the last one and sets a flag, and the service adds a warning. Today the parser overwrites the outcome silently. A fixture with `CALL` checks the exact markup during implementation.

### 4. Service

- `list_tables` and `describe_table` without `schema` support: ADR-0018. `list_tables` needs a database for MySQL. In `describe_table`, the prefix of `db.table` is the database.
- `explain(analyze=true)` uses the flavor from the server info.
- `execute` with `atomic` or `dry_run`: the engine check before the run (ADR-0016). For `dry_run`, the warnings of the added `ROLLBACK` are read before its result is removed, and a 1196 warning changes the outcome (ADR-0016).
- `execute` without `atomic` and `dry_run` on a dialect with `adminer_reports_rollback = False`: the outcome is inferred (ADR-0017).

### Metadata SQL

`{db}` is `COALESCE({quoted database prefix or NULL}, DATABASE())`. The output columns match the PostgreSQL SQL, so `service.describe_table` does not change: booleans as `'t'`/`'f'`, column lists as JSON text.

```sql
-- list_databases
SELECT schema_name FROM information_schema.schemata
WHERE schema_name NOT IN ('information_schema', 'performance_schema', 'mysql', 'sys') ORDER BY schema_name;

-- list_tables (database required, ADR-0018)
SELECT table_schema AS `schema`, table_name AS name,
  CASE table_type WHEN 'BASE TABLE' THEN 'table' WHEN 'SYSTEM VERSIONED' THEN 'table'
    WHEN 'VIEW' THEN 'view' WHEN 'SYSTEM VIEW' THEN 'view' WHEN 'SEQUENCE' THEN 'sequence'
    ELSE LOWER(table_type) END AS type,
  CASE WHEN table_type <> 'VIEW' THEN table_rows END AS estimated_rows,
  CASE WHEN table_type <> 'VIEW' THEN NULLIF(table_comment, '') END AS comment
FROM information_schema.tables WHERE table_schema = DATABASE() ORDER BY table_name;

-- describe_table: columns
SELECT column_name, column_type, CASE is_nullable WHEN 'YES' THEN 't' ELSE 'f' END,
  NULLIF(column_default, 'NULL'), NULLIF(column_comment, ''), NULLIF(extra, '')
FROM information_schema.columns WHERE table_schema = {db} AND table_name = {table} ORDER BY ordinal_position;

-- describe_table: indexes
SELECT index_name, CASE WHEN index_name = 'PRIMARY' THEN 't' ELSE 'f' END,
  CASE WHEN non_unique = 0 THEN 't' ELSE 'f' END,
  CONCAT('[', GROUP_CONCAT(JSON_QUOTE(CONCAT(COALESCE(column_name, '(expression)'),
    COALESCE(CONCAT('(', sub_part, ')'), ''))) ORDER BY seq_in_index SEPARATOR ','), ']'),
  index_type
FROM information_schema.statistics WHERE table_schema = {db} AND table_name = {table}
GROUP BY index_name, non_unique, index_type ORDER BY index_name;

-- describe_table: foreign keys
SELECT constraint_name,
  CONCAT('[', GROUP_CONCAT(JSON_QUOTE(column_name) ORDER BY ordinal_position SEPARATOR ','), ']'),
  referenced_table_schema, referenced_table_name,
  CONCAT('[', GROUP_CONCAT(JSON_QUOTE(referenced_column_name) ORDER BY ordinal_position SEPARATOR ','), ']')
FROM information_schema.key_column_usage
WHERE table_schema = {db} AND table_name = {table} AND referenced_table_name IS NOT NULL
GROUP BY constraint_name, referenced_table_schema, referenced_table_name ORDER BY constraint_name;
```

The table-info statement is the `information_schema.tables` query filtered by `{db}` and `{table}`, plus `engine` (ADR-0018). `GROUP_CONCAT` is limited by `group_concat_max_len` (default 1024 bytes). This is enough for index and key column lists. A longer list would give invalid JSON, which the service reports as a metadata error, not as a wrong result.

## Alternatives considered

- **Reuse the PostgreSQL classifier with `sqlglot_dialect = "mysql"`** – rejected. G2, G3, G4 and F6 show four ways around the guard.
- **Two dialects, `mysql` and `mariadb`** – rejected in ADR-0015. Adminer has one driver id, and the profile cannot be trusted to name the flavor.
- **Disable `atomic` and `dry_run` for MySQL** – option A in ADR-0016, rejected.
- **Normalize the metadata in Python per dialect** – more code in the service. The SQL normalization was validated on both servers.
- **Read the flavor from the Adminer breadcrumb** – one more markup dependency, rejected in ADR-0015.

## Impact

- **Compatibility:** no configuration change. Tool outputs get additive fields: `columns[].extra` and `engine` (ADR-0018), which are `null` for PostgreSQL. PostgreSQL outputs otherwise do not change. The parser change for warning tables affects only MySQL markup.
- **Security:** closes G2–G4 and F6 before MySQL is enabled. Each one gets a regression test.
- **Load:** `atomic` and `dry_run` on MySQL make one extra metadata request (ADR-0016). The server info costs one request per session, only when needed.

## Testing

- Parser: fixtures recorded from MySQL and MariaDB, with `MySQLi` and with `PDO_MySQL` (RFC-0003): values, warnings with a result, warnings on `ROLLBACK`, error, empty result, executable comment, `CALL` with several results, login failure, no database.
- Classifier: a table-driven test of every row in the two tables above, with the expected decision for `query`, for `execute`, and for `execute` with `atomic`/`dry_run`.
- Dialect: quoting (`'`, `\`), the EXPLAIN form per flavor.
- Integration (RFC-0003): the shared scenarios on every server version in the matrix and with both extensions, plus MySQL-specific ones: guard bypass attempts sent through `execute` (they must not reach `query`), a write in a function to InnoDB and to MyISAM, silent rollback, `dry_run` and `atomic` on MyISAM, warnings with rows, `EXPLAIN ANALYZE` on both flavors, a `db.table` prefix.

## Rollout plan

1. Parser fix for warning tables, plus MySQL fixtures (needs the Docker services from RFC-0003).
2. `Category` module, dialect data in the classifier, MySQL `SET` parsing, regression tests for every finding.
3. `MySqlDialect`, registration, `sql_server_info`, `check` CLI, server info cache.
4. Service: ADR-0016, ADR-0017, ADR-0018.
5. Integration tests and CI (RFC-0003).
6. Update the reference documents (architecture, adminer-protocol, sql-safety, tools, configuration, development), README and CHANGELOG. Set PRD-0002 and this RFC to Implemented.

Steps 1 and 2 do not enable MySQL. `get_dialect("server")` keeps failing until step 3, so a half-finished state never runs against a real server.

## Open questions

None. Resolved in PRD-0002 ("Decisions").

## Implementation notes

Differences from the proposal, found during implementation (2026-12-01):

- **Several results of one statement** (`CALL`): the parser keeps the error if there is one, else the **first** result set, else the last outcome, and counts the rest in `dropped_results`. Keeping the last outcome, as proposed, would return only the final "Query executed OK" of a `CALL`. With PDO_MySQL, Adminer cannot run such a `CALL` at all ("pending result sets").
- **PDO findings confirmed** (P1–P3): PDO_MySQL prints `ROLLBACK -- Adminer`; `columns[].table` is `null`; `TEXT` is reported as `blob`. PDO_PgSQL also has no `columns[].table` and prints no notices.
- **Triggers in the engine check** (ADR-0016): MySQL shows a trigger in `information_schema.triggers` only to users with the `TRIGGER` privilege, so the warning before the run depends on it. The check after a `dry_run` (warning 1196) does not.
- **MySQL 9.7** (Docker image) runs with `enforce_gtid_consistency`, which refuses a transaction that changes both InnoDB and MyISAM tables. A `dry_run` through such a trigger then fails with an error and saves nothing, instead of `rollback_incomplete`.
- `REPLACE` is not parsed by sqlglot (`mysql`); the classifier parses it as `INSERT` with the same syntax.
- The engine check uses `WHERE (schema, table) OR …` on `information_schema.tables` instead of a join with a derived table of literals, to avoid collation conflicts.
- `atomic` and `dry_run` start with `START TRANSACTION;` on MySQL (`BEGIN` works too, but `START TRANSACTION` cannot be read as a compound-statement `BEGIN`).
- **Review findings** (an independent review of the implementation, all fixed with regression tests):
  - F7 was incomplete: MySQL reads `--` followed by a tab, CR, VT or FF as a comment, Adminer only `-- ` with a space. Such SQL is now rejected.
  - `SET NAMES gbk` (also `big5`, `sjis`, `cp932`, `gb18030`, and `character_set_*`) lets a backslash become the second byte of a character, so a string ends where the classifier does not expect it, and the server runs the rest through `multi_query`. Only `utf8`, `utf8mb3`, `utf8mb4`, `latin1`, `ascii` and `binary` stay `session`.
  - `ANSI_QUOTES` in `sql_mode` changes the splitting like `NO_BACKSLASH_ESCAPES`; both are checked.
  - `SHOW … WHERE` can call functions; they are checked now.
  - The inferred rollback (ADR-0017) uses the MySQL list of implicit-commit statements instead of the `ddl`/`unknown` categories (`CALL`, `DO` and `SET` do not commit), and models `SET autocommit = 0` (every statement after a commit opens a new transaction). The warning before the run uses the same model.
  - A failed `atomic` or `dry_run` on MySQL warns that a change of a non-transactional table through a trigger or function cannot be detected, because Adminer's own rollback prints no warnings.
  - A non-`CALL` statement with several results gets a warning: it means that the server ran SQL that the classifier did not see.
  - `WHERE -1` and `WHERE '1'` count as always true.
