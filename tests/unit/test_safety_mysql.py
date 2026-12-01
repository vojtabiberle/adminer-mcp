"""Classifier rules for MySQL and MariaDB (RFC-0002). Every bypass found is a case here."""

from __future__ import annotations

import re
from typing import Any

import pytest

from adminer_mcp.dialects import get_dialect
from adminer_mcp.errors import PolicyError
from adminer_mcp.safety import (
    Category,
    ExecuteMode,
    check_execute,
    check_query,
    classify,
    transaction_open_at_end,
)

MY = get_dialect("server")


def categories(sql: str) -> list[Category]:
    classification = classify(sql, MY)
    assert classification.parse_error is None
    return [statement.category for statement in classification.statements]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        # reads
        ("SELECT 1", Category.READ),
        ("SELECT * FROM orders WHERE id = 1", Category.READ),
        ("SHOW TABLES", Category.READ),
        ("SHOW TABLES LIKE 'ord%'", Category.READ),
        ("SHOW DATABASES WHERE `Database` LIKE 'a%'", Category.READ),
        ("SHOW CREATE TABLE orders", Category.READ),
        ("DESCRIBE orders", Category.READ),
        ("DESC orders", Category.READ),
        ("DESC app.orders status", Category.READ),
        ("EXPLAIN orders", Category.READ),
        ("EXPLAIN `orders`", Category.READ),
        ("EXPLAIN SELECT 1", Category.READ),
        ("EXPLAIN FORMAT=JSON SELECT * FROM orders", Category.READ),
        ("EXPLAIN FORMAT=TREE DELETE FROM orders", Category.READ),
        ("DESCRIBE SELECT 1", Category.READ),
        ("EXPLAIN ANALYZE SELECT * FROM orders", Category.READ),
        ("ANALYZE SELECT * FROM orders", Category.READ),  # MariaDB
        ("TABLE orders", Category.READ),
        ("HELP 'select'", Category.READ),
        ("WITH x AS (SELECT 1) SELECT * FROM x", Category.READ),
        # statements that run a write behind EXPLAIN/ANALYZE
        ("EXPLAIN ANALYZE DELETE FROM orders WHERE id = 1", Category.DML),
        ("ANALYZE UPDATE orders SET status = 'x' WHERE id = 1", Category.DML),
        ("ANALYZE FORMAT=JSON DELETE FROM orders WHERE id = 1", Category.DML),
        ("ANALYZE TABLE orders", Category.DDL),
        ("ANALYZE NO_WRITE_TO_BINLOG TABLE orders", Category.DDL),
        # SET
        ("SET NAMES utf8mb4", Category.SESSION),
        ("SET NAMES 'latin1' COLLATE latin1_swedish_ci", Category.SESSION),
        ("SET CHARACTER SET utf8mb4", Category.SESSION),
        ("SET CHARSET ascii", Category.SESSION),
        # multibyte charsets where a backslash can end a character (review finding)
        ("SET NAMES gbk", Category.UNKNOWN),
        ("SET CHARACTER SET sjis", Category.UNKNOWN),
        ("SET character_set_client = big5", Category.UNKNOWN),
        ("SET @@session.character_set_connection = 'cp932'", Category.UNKNOWN),
        ("SET character_set_results = utf8mb4", Category.SESSION),
        ("SET @a = 1", Category.SESSION),
        ("SET @a := 1, @b = 'x'", Category.SESSION),
        ("SET SESSION sql_safe_updates = ON", Category.SESSION),
        ("SET max_execution_time = 1000", Category.SESSION),
        ("SET @@session.max_execution_time = 1000", Category.SESSION),
        ("SET @@session.transaction_read_only = 0", Category.SESSION_PRIVILEGED),
        ("SET @@transaction_read_only = 0", Category.SESSION_PRIVILEGED),
        ("SET @@local.tx_read_only = 0", Category.SESSION_PRIVILEGED),
        ("SET SESSION transaction_read_only = OFF", Category.SESSION_PRIVILEGED),
        ("SET transaction_read_only = 0", Category.SESSION_PRIVILEGED),
        ("SET @a = 1, SESSION transaction_read_only = 0", Category.SESSION_PRIVILEGED),
        ("SET SESSION TRANSACTION READ WRITE", Category.SESSION_PRIVILEGED),
        ("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE", Category.SESSION_PRIVILEGED),
        ("SET ROLE ALL", Category.SESSION_PRIVILEGED),
        ("SET GLOBAL read_only = 1", Category.UNKNOWN),
        ("SET GLOBAL TRANSACTION READ ONLY", Category.UNKNOWN),
        ("SET @@global.max_connections = 10", Category.UNKNOWN),
        ("SET PERSIST max_connections = 10", Category.UNKNOWN),
        ("SET @@persist_only.max_connections = 10", Category.UNKNOWN),
        ("SET @a = 1, GLOBAL max_connections = 10", Category.UNKNOWN),
        ("SET PASSWORD = 'x'", Category.UNKNOWN),
        ("SET DEFAULT ROLE ALL TO u", Category.UNKNOWN),
        ("SET STATEMENT max_statement_time = 1 FOR DELETE FROM orders", Category.UNKNOWN),
        ("SET sql_mode = 'NO_BACKSLASH_ESCAPES'", Category.UNKNOWN),
        ("SET autocommit = 0", Category.TRANSACTION),
        ("SET @@session.autocommit = 1", Category.TRANSACTION),
        # transactions and implicit commits
        ("START TRANSACTION", Category.TRANSACTION),
        ("BEGIN", Category.TRANSACTION),
        ("COMMIT", Category.TRANSACTION),
        ("LOCK TABLES orders WRITE", Category.TRANSACTION),
        ("LOCK TABLE orders READ", Category.TRANSACTION),
        ("UNLOCK TABLES", Category.TRANSACTION),
        ("XA START 'x'", Category.TRANSACTION),
        # writes
        ("INSERT INTO log (message) VALUES ('x')", Category.DML),
        ("REPLACE INTO log (id, message) VALUES (1, 'x')", Category.DML),
        ("INSERT INTO t SELECT 1 ON DUPLICATE KEY UPDATE a = 1", Category.DML),
        ("UPDATE orders SET status = 'x' WHERE id = 1 LIMIT 1", Category.DML),
        ("SELECT 1 INTO @x", Category.DML),
        ("SELECT * FROM orders FOR UPDATE", Category.LOCK),
        ("SELECT * FROM orders LOCK IN SHARE MODE", Category.LOCK),
        # server commands and DDL
        ("SELECT * FROM orders INTO OUTFILE '/tmp/x'", Category.UNKNOWN),
        ("SELECT * FROM orders INTO DUMPFILE '/tmp/x'", Category.UNKNOWN),
        ("RESET MASTER", Category.UNKNOWN),
        ("RESET PERSIST", Category.UNKNOWN),
        ("LOAD DATA INFILE '/etc/passwd' INTO TABLE t", Category.UNKNOWN),
        ("KILL 5", Category.UNKNOWN),
        ("FLUSH PRIVILEGES", Category.UNKNOWN),
        ("RENAME TABLE a TO b", Category.UNKNOWN),
        ("OPTIMIZE TABLE t", Category.UNKNOWN),
        ("REPAIR TABLE t", Category.UNKNOWN),
        ("CHECK TABLE t", Category.UNKNOWN),
        ("CHECKSUM TABLE t", Category.UNKNOWN),
        ("HANDLER t OPEN", Category.UNKNOWN),
        ("INSTALL PLUGIN x SONAME 'x.so'", Category.UNKNOWN),
        ("PURGE BINARY LOGS TO 'x'", Category.UNKNOWN),
        ("START REPLICA", Category.UNKNOWN),
        ("STOP REPLICA", Category.UNKNOWN),
        ("SHUTDOWN", Category.UNKNOWN),
        ("PREPARE s FROM 'DELETE FROM t'", Category.UNKNOWN),
        ("CREATE TABLE x (a int)", Category.DDL),
        ("CALL two_results()", Category.DDL),
        ("DO SLEEP(1)", Category.DDL),
        ("TRUNCATE TABLE orders", Category.DDL),
    ],
)
def test_category(sql: str, expected: Category) -> None:
    assert categories(sql) == [expected]


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("USE other", "use the database parameter"),
        ("SELECT 1; USE other; SELECT 2", "use the database parameter"),
        ("DELIMITER //", "DELIMITER is not supported"),
        ("SELECT 1; /*!50000 DELETE FROM orders */", "executable comments"),
        ("/*! DROP TABLE orders */", "executable comments"),
        ("SELECT 1 /*M!100000 , SLEEP(5) */", "executable comments"),
        # MySQL reads '--<tab>' as a comment, Adminer does not (review finding)
        ("SELECT 1 --\t; SET SESSION TRANSACTION READ WRITE; SELECT 2", "with a space"),
        ("INSERT INTO log (message) VALUES ('x') --\r; DROP TABLE orders", "with a space"),
    ],
)
def test_always_rejected(sql: str, reason: str) -> None:
    for check in (
        lambda c: check_query(c, MY),
        lambda c: check_execute(
            c, MY, allow_write=True, allow_ddl=True, allow_full_table=True,
            atomic=False, dry_run=False, profile_name="p",
        ),
    ):  # fmt: skip
        with pytest.raises(PolicyError, match=re.escape(reason)):
            check(classify(sql, MY))


def test_split_matches_adminer() -> None:
    # '#' and '-- ' are line comments; '--' without a space is not (RFC-0002, F7).
    assert [s.sql for s in classify("SELECT 1 # c ; x\n; SELECT 2", MY).statements] == [
        "SELECT 1",
        "SELECT 2",
    ]
    statements = classify("UPDATE t SET a = 1 WHERE id = 1--1; DELETE FROM t", MY).statements
    assert [s.keyword for s in statements] == ["UPDATE", "DELETE"]
    assert [s.sql for s in classify("SELECT 'a\\'; b'; SELECT 2", MY).statements] == [
        "SELECT 'a\\'; b'",
        "SELECT 2",
    ]


def test_write_targets() -> None:
    def targets(sql: str) -> list[tuple[str | None, str]]:
        [statement] = classify(sql, MY).statements
        return statement.targets

    assert targets("INSERT INTO log (message) VALUES ('x')") == [(None, "log")]
    assert targets("REPLACE INTO app.log (id) VALUES (1)") == [("app", "log")]
    assert targets("UPDATE orders o JOIN customers c ON c.id = o.customer_id SET o.status = 'x'"
                   " WHERE c.id = 1") == [(None, "orders"), (None, "customers")]  # fmt: skip
    assert targets("DELETE o FROM orders o JOIN log l ON l.id = o.id WHERE l.id = 1") == [
        (None, "orders")
    ]
    assert targets("SELECT 1") == []


class TestQueryPolicy:
    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT 1",
            "SET NAMES utf8mb4; SELECT 1",
            "SET @x = 5; SELECT @x",
            "DESCRIBE orders",
            "EXPLAIN FORMAT=JSON SELECT * FROM orders",
            "EXPLAIN ANALYZE SELECT * FROM orders",
            "ANALYZE SELECT * FROM orders",
            "SHOW WARNINGS",
        ],
    )
    def test_allowed(self, sql: str) -> None:
        check_query(classify(sql, MY), MY)

    @pytest.mark.parametrize(
        ("sql", "message"),
        [
            ("SET @@session.transaction_read_only = 0; SELECT archive_orders()", "privileged"),
            ("SET @a = 1, SESSION transaction_read_only = 0", "privileged"),
            ("SET GLOBAL read_only = 1", "server-wide"),
            ("RESET MASTER", "unknown"),
            ("SET PASSWORD = 'x'", "unknown"),
            ("SET STATEMENT max_statement_time = 1 FOR DELETE FROM t", "unknown"),
            ("SET autocommit = 0", "transaction"),
            ("REPLACE INTO t VALUES (1)", "dml"),
            ("ANALYZE DELETE FROM t WHERE id = 1", "ANALYZE runs the statement"),
            ("SELECT SLEEP(10)", "side effects: sleep"),
            ("SELECT GET_LOCK('a', 10)", "get_lock"),
            ("SELECT LOAD_FILE('/etc/passwd')", "load_file"),
            ("SELECT BENCHMARK(1000000, MD5('x'))", "benchmark"),
            ("SET @x = GET_LOCK('a', 10)", "get_lock"),
            ("SET @x = (SELECT SLEEP(5))", "sleep"),
            ("SELECT * FROM t INTO OUTFILE '/tmp/x'", "writes a file"),
            ("LOCK TABLES t READ", "transaction"),
            ("SHOW DATABASES WHERE get_lock('x', 0) = 1", "get_lock"),
            ("SET NAMES gbk; SELECT 1", "character set"),
        ],
    )
    def test_rejected(self, sql: str, message: str) -> None:
        with pytest.raises(PolicyError, match=re.escape(message)):
            check_query(classify(sql, MY), MY)


def execute(sql: str, **overrides: Any) -> Any:
    options: dict[str, Any] = {
        "allow_write": True,
        "allow_ddl": False,
        "allow_full_table": False,
        "atomic": False,
        "dry_run": False,
        "profile_name": "staging",
    }
    options.update(overrides)
    return check_execute(classify(sql, MY), MY, **options)


class TestExecutePolicy:
    @pytest.mark.parametrize(
        "sql", ["DELETE FROM orders WHERE -1", "DELETE FROM orders WHERE '1'",
                "UPDATE orders SET a = 1 WHERE '2abc'"],
    )  # fmt: skip
    def test_constant_true_where(self, sql: str) -> None:
        with pytest.raises(PolicyError, match="changes every row of orders"):
            execute(sql)

    def test_replace_and_update_limit(self) -> None:
        execute("REPLACE INTO log (id, message) VALUES (1, 'x')")
        with pytest.raises(PolicyError, match="changes every row of orders"):
            execute("UPDATE orders SET status = 'x' LIMIT 5")

    @pytest.mark.parametrize(
        "sql",
        [
            "SET STATEMENT max_statement_time = 1 FOR DELETE FROM orders",
            "SET GLOBAL max_connections = 10",
            "RESET MASTER",
            "LOAD DATA INFILE '/tmp/x' INTO TABLE t",
            "SELECT * FROM t INTO OUTFILE '/tmp/x'",
            "RENAME TABLE a TO b",
        ],
    )
    def test_needs_allow_ddl(self, sql: str) -> None:
        with pytest.raises(PolicyError, match="needs allow_ddl"):
            execute(sql)

    @pytest.mark.parametrize("mode", ["atomic", "dry_run"])
    @pytest.mark.parametrize(
        "sql", ["SET autocommit = 1", "LOCK TABLES t WRITE", "UNLOCK TABLES", "START TRANSACTION"]
    )
    def test_implicit_commit_is_rejected_in_a_block(self, mode: str, sql: str) -> None:
        with pytest.raises(PolicyError, match="controls the transaction"):
            execute(f"UPDATE t SET a = 1 WHERE id = 1; {sql}", **{mode: True})

    @pytest.mark.parametrize("mode", ["atomic", "dry_run"])
    def test_ddl_is_rejected_in_a_block(self, mode: str) -> None:
        with pytest.raises(PolicyError, match="commits implicitly"):
            execute("CREATE TABLE x (a int)", allow_ddl=True, **{mode: True})

    def test_dry_run_rejects_locks(self) -> None:
        with pytest.raises(PolicyError, match="rollback does not undo: get_lock"):
            execute("INSERT INTO t (a) VALUES (GET_LOCK('x', 1))", dry_run=True)

    def test_modes(self) -> None:
        assert execute("UPDATE t SET a = 1 WHERE id = 1", dry_run=True).mode == ExecuteMode.DRY_RUN
        assert execute("BEGIN; UPDATE t SET a = 1 WHERE id = 1").mode == ExecuteMode.EXPLICIT


@pytest.mark.parametrize(
    ("sql", "open_at_end"),
    [
        ("START TRANSACTION; INSERT INTO t VALUES (1)", True),
        ("START TRANSACTION; INSERT INTO t VALUES (1); COMMIT", False),
        ("START TRANSACTION; INSERT INTO t VALUES (1); CREATE TABLE x (a int)", False),
        ("START TRANSACTION; INSERT INTO t VALUES (1); CALL p()", True),  # CALL does not commit
        ("START TRANSACTION; INSERT INTO t VALUES (1); DO 1", True),
        ("START TRANSACTION; INSERT INTO t VALUES (1); SET sql_mode = ''", True),
        ("START TRANSACTION; INSERT INTO t VALUES (1); ANALYZE SELECT 1", True),
        ("START TRANSACTION; INSERT INTO t VALUES (1); ANALYZE TABLE t", False),
        ("START TRANSACTION; INSERT INTO t VALUES (1); LOCK TABLES t WRITE", False),
        ("START TRANSACTION; SAVEPOINT a; ROLLBACK TO SAVEPOINT a", True),
        ("SET autocommit = 0", False),
        ("SET autocommit = 0; INSERT INTO t VALUES (1)", True),
        ("SET autocommit = 'OFF'; INSERT INTO t VALUES (1)", True),
        ("SET autocommit = 0; INSERT INTO t VALUES (1); COMMIT", False),
        ("SET autocommit = 0; INSERT INTO t VALUES (1); COMMIT; INSERT INTO t VALUES (2)", True),
        ("SET autocommit = 0; INSERT INTO t VALUES (1); SET autocommit = 1", False),
    ],
)
def test_transaction_open_at_end(sql: str, open_at_end: bool) -> None:
    statements = classify(sql, MY).statements
    assert transaction_open_at_end(statements, MY) is open_at_end


def test_transaction_open_at_end_stops_at_the_failed_statement() -> None:
    statements = classify("INSERT INTO t VALUES (1); START TRANSACTION; COMMIT", MY).statements
    assert transaction_open_at_end(statements, MY, failed=3)
    assert not transaction_open_at_end(statements, MY, failed=2)


def test_warning_ignores_a_transaction_closed_by_ddl() -> None:
    plan = execute("START TRANSACTION; INSERT INTO t VALUES (1); CREATE TABLE x (a int)",
                   allow_ddl=True)  # fmt: skip
    assert plan.warnings == []
