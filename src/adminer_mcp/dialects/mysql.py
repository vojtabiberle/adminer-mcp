"""MySQL and MariaDB (Adminer driver `server`), RFC-0002 and ADR-0015."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import ClassVar, Literal

from adminer_mcp.categories import Category
from adminer_mcp.dialects.base import Dialect, Flavor

_SYSTEM_DATABASES = "('information_schema', 'performance_schema', 'mysql', 'sys')"

_TABLE_TYPE = (
    "CASE table_type WHEN 'BASE TABLE' THEN 'table' WHEN 'SYSTEM VERSIONED' THEN 'table'"
    " WHEN 'VIEW' THEN 'view' WHEN 'SYSTEM VIEW' THEN 'view' WHEN 'SEQUENCE' THEN 'sequence'"
    " ELSE LOWER(table_type) END"
)

_TABLE_COLUMNS = (
    f"table_schema, table_name, {_TABLE_TYPE},"
    " CASE WHEN table_type <> 'VIEW' THEN table_rows END,"
    " CASE WHEN table_type <> 'VIEW' THEN NULLIF(table_comment, '') END, engine"
)


_TABLE_COLUMNS_INFO = (
    f"table_schema, table_name, {_TABLE_TYPE},"
    " CASE WHEN table_type <> 'VIEW' THEN NULLIF(table_comment, '') END, engine"
)


def _json_list(expression: str, order: str) -> str:
    """A JSON array built from the rows of a group, in the given order."""
    return (
        f"CONCAT('[', GROUP_CONCAT(JSON_QUOTE({expression}) ORDER BY {order} SEPARATOR ','), ']')"
    )


class MySqlDialect(Dialect):
    adminer_driver = "server"
    sqlglot_dialect = "mysql"
    supports_schemas = False
    transactional_ddl = False
    supports_dry_run = True
    uses_server_info = True
    adminer_reports_rollback = False  # MySQLi; PDO_MySQL prints the marker (RFC-0002, P1)

    side_effect_functions: ClassVar[tuple[str, ...]] = (
        "sleep",
        "benchmark",
        "get_lock",
        "release_lock",
        "release_all_locks",
        "load_file",
        "master_pos_wait",
        "source_pos_wait",
        "wait_for_executed_gtid_set",
        "wait_until_sql_thread_after_gtids",
        "nextval",
        "setval",
        "sys_exec",
        "sys_eval",
    )

    non_rollbackable_functions: ClassVar[tuple[str, ...]] = (
        "get_lock",
        "release_lock",
        "release_all_locks",
        "nextval",
        "setval",
        "sys_exec",
        "sys_eval",
    )

    guarded_settings = frozenset({"transaction_read_only", "tx_read_only"})

    transactional_engines = frozenset({"innodb", "ndbcluster", "ndb", "rocksdb", "tokudb"})

    set_syntax: ClassVar[Literal["postgres", "mysql"]] = "mysql"

    keyword_categories: ClassVar[Mapping[str, Category]] = {
        # They commit an open transaction implicitly (RFC-0002, T3).
        "LOCK": Category.TRANSACTION,
        "UNLOCK": Category.TRANSACTION,
        "XA": Category.TRANSACTION,
        # MySQL RESET is a server command (RESET MASTER, RESET PERSIST, …).
        "RESET": Category.UNKNOWN,
        "HELP": Category.READ,
    }

    dml_keywords = frozenset({"REPLACE"})
    explain_keywords = frozenset({"EXPLAIN", "DESCRIBE", "DESC"})
    explain_options = frozenset({"ANALYZE", "EXTENDED", "PARTITIONS"})
    explain_table = True
    analyze_runs_statement = True

    rejected_keywords: ClassVar[Mapping[str, str]] = {
        "DELIMITER": "DELIMITER is not supported.",
        "USE": "USE changes the database of the request; use the database parameter.",
    }

    rejected_patterns = (
        (
            re.compile(r"/\*M?!"),
            "MySQL executable comments (/*! … */) are not supported: Adminer runs them, but the"
            " classifier cannot check them",
        ),
        (
            re.compile(r"--[\t\r\x0b\x0c]"),
            "'--' followed by a tab or another control character is a comment for MySQL but not"
            " for Adminer, so the statements would split differently; write '-- ' with a space",
        ),
    )

    # MySQL manual, "Statements That Cause an Implicit Commit". CALL, DO, SET (except
    # autocommit), PREPARE and HANDLER do not commit.
    implicit_commit_keywords = frozenset(
        {
            "CREATE", "ALTER", "DROP", "RENAME", "TRUNCATE", "GRANT", "REVOKE", "ANALYZE",
            "CHECK", "OPTIMIZE", "REPAIR", "FLUSH", "RESET", "CACHE", "LOAD", "INSTALL",
            "UNINSTALL", "START", "STOP", "CHANGE", "LOCK", "UNLOCK", "IMPORT",
        }
    )  # fmt: skip

    split_sensitive_sql_modes = frozenset({"NO_BACKSLASH_ESCAPES", "ANSI_QUOTES"})

    begin_sql = "START TRANSACTION;"

    def read_only_prelude(self) -> str:
        return "SET SESSION TRANSACTION READ ONLY;"

    def sql_server_info(self) -> str:
        return "SELECT DATABASE(), CURRENT_USER(), VERSION(), @@SESSION.sql_mode"

    def flavor_of(self, version: str) -> Flavor:
        return "mariadb" if "mariadb" in version.lower() else "mysql"

    @staticmethod
    def quote_literal(value: str) -> str:
        """Doubles quotes and backslashes: safe with and without NO_BACKSLASH_ESCAPES."""
        return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"

    def _database(self, database: str | None) -> str:
        return self.quote_literal(database) if database else "DATABASE()"

    def sql_list_databases(self) -> str:
        return (
            "SELECT schema_name FROM information_schema.schemata"
            f" WHERE schema_name NOT IN {_SYSTEM_DATABASES} ORDER BY schema_name"
        )

    def sql_list_schemas(self) -> str:
        raise NotImplementedError("MySQL has no schemas")

    def sql_list_tables(self, schema: str | None) -> str:
        return (
            f"SELECT {_TABLE_COLUMNS} FROM information_schema.tables"
            f" WHERE table_schema = {self._database(schema)} ORDER BY table_name"
        )

    def sql_describe_table(self, table: str, schema: str | None) -> list[str]:
        where = (
            f"table_schema = {self._database(schema)} AND table_name = {self.quote_literal(table)}"
        )
        return [
            f"SELECT {_TABLE_COLUMNS_INFO} FROM information_schema.tables WHERE {where}",
            "SELECT column_name, column_type, CASE is_nullable WHEN 'YES' THEN 't' ELSE 'f' END,"
            " NULLIF(column_default, 'NULL'), NULLIF(column_comment, ''), NULLIF(extra, '')"
            f" FROM information_schema.columns WHERE {where} ORDER BY ordinal_position",
            "SELECT index_name, CASE WHEN index_name = 'PRIMARY' THEN 't' ELSE 'f' END,"
            " CASE WHEN non_unique = 0 THEN 't' ELSE 'f' END, "
            + _json_list(
                "CONCAT(COALESCE(column_name, '(expression)'),"
                " COALESCE(CONCAT('(', sub_part, ')'), ''))",
                "seq_in_index",
            )
            + ", index_type"
            f" FROM information_schema.statistics WHERE {where}"
            " GROUP BY index_name, non_unique, index_type ORDER BY index_name",
            "SELECT constraint_name, "
            + _json_list("column_name", "ordinal_position")
            + ", referenced_table_schema, referenced_table_name, "
            + _json_list("referenced_column_name", "ordinal_position")
            + f" FROM information_schema.key_column_usage WHERE {where}"
            " AND referenced_table_name IS NOT NULL"
            " GROUP BY constraint_name, referenced_table_schema, referenced_table_name"
            " ORDER BY constraint_name",
        ]

    def sql_explain(self, sql: str, analyze: bool, flavor: Flavor | None = None) -> str:
        if not analyze:
            return f"EXPLAIN {sql}"
        # MySQL 8.0.18+: EXPLAIN ANALYZE; MariaDB: ANALYZE <statement> (RFC-0002, E1).
        return f"ANALYZE {sql}" if flavor == "mariadb" else f"EXPLAIN ANALYZE {sql}"

    def sql_engines(self, database: str | None, tables: list[tuple[str | None, str]]) -> str:
        targets = " OR ".join(
            f"(t.table_schema = {self._database(db or database)}"
            f" AND t.table_name = {self.quote_literal(name)})"
            for db, name in tables
        )
        return (
            "SELECT t.table_schema, t.table_name, t.engine, t.table_type,"
            " (SELECT COUNT(*) FROM information_schema.triggers tr"
            " WHERE tr.event_object_schema = t.table_schema"
            " AND tr.event_object_table = t.table_name)"
            f" FROM information_schema.tables t WHERE {targets}"
        )
