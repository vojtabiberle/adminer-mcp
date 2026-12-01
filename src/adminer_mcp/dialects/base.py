"""Everything that differs between Adminer drivers (ADR-0009)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import ClassVar, Literal

from adminer_mcp.categories import Category

Flavor = Literal["postgres", "mysql", "mariadb"]


class Dialect(ABC):
    adminer_driver: ClassVar[str]
    """Driver id in the URL and in auth[driver]."""

    sqlglot_dialect: ClassVar[str]
    """Dialect name for sqlglot (classifier)."""

    supports_schemas: ClassVar[bool]
    """Whether the `schema` (Adminer `ns`) parameter applies."""

    transactional_ddl: ClassVar[bool]
    """DDL can run inside a transaction and is rolled back with it."""

    supports_dry_run: ClassVar[bool]
    """`execute(dry_run=True)` is enabled for this dialect (ADR-0014)."""

    uses_server_info: ClassVar[bool] = False
    """The service needs `sql_server_info()` for some decisions: the flavor for EXPLAIN
    ANALYZE and `sql_mode` for SQL with backslashes (ADR-0015)."""

    adminer_reports_rollback: ClassVar[bool] = True
    """Adminer can print `ROLLBACK -- Adminer` for this driver. If not, the service infers
    the final rollback from the classified statements (ADR-0017)."""

    side_effect_functions: ClassVar[tuple[str, ...]] = ()
    """fnmatch patterns of functions that `query` rejects (docs/sql-safety.md)."""

    non_rollbackable_functions: ClassVar[tuple[str, ...]] = ()
    """fnmatch patterns of functions whose effects a rollback does not undo (ADR-0014)."""

    guarded_settings: ClassVar[frozenset[str]] = frozenset()
    """Settings that `query` must not change, because they would turn off the read-only guard."""

    # -- classifier data (logic in safety.py) ------------------------------------------

    set_syntax: ClassVar[Literal["postgres", "mysql"]] = "postgres"
    """How SET and RESET are classified (RFC-0002)."""

    keyword_categories: ClassVar[Mapping[str, Category]] = {}
    """Leading keywords with a fixed category, checked before the generic rules."""

    dml_keywords: ClassVar[frozenset[str]] = frozenset()
    """Leading keywords that are parsed like INSERT (in addition to the generic ones)."""

    explain_keywords: ClassVar[frozenset[str]] = frozenset({"EXPLAIN"})
    """Keywords that work like EXPLAIN."""

    explain_options: ClassVar[frozenset[str]] = frozenset({"ANALYZE", "ANALYSE", "VERBOSE"})
    """EXPLAIN options without a value that may precede the statement."""

    explain_table: ClassVar[bool] = False
    """`EXPLAIN <table>` describes a table (MySQL), so it reads."""

    analyze_runs_statement: ClassVar[bool] = False
    """`ANALYZE <statement>` runs the statement and shows its plan (MariaDB)."""

    rejected_keywords: ClassVar[Mapping[str, str]] = {"DELIMITER": "DELIMITER is not supported."}
    """Leading keywords that both tools always reject, with the reason."""

    rejected_patterns: ClassVar[tuple[tuple[re.Pattern[str], str], ...]] = ()

    implicit_commit_keywords: ClassVar[frozenset[str]] = frozenset()
    """Leading keywords that commit an open transaction implicitly (MySQL DDL and others)."""

    split_sensitive_sql_modes: ClassVar[frozenset[str]] = frozenset()
    """sql_mode flags under which SQL with a backslash splits differently in Adminer and in
    the classifier, so it is rejected (ADR-0015)."""
    """Patterns anywhere in the SQL that both tools always reject, with the reason."""

    transactional_engines: ClassVar[frozenset[str]] = frozenset()
    """Storage engines (lower case) that roll back. Non-empty means that `atomic` and
    `dry_run` check the engine of every target table first (ADR-0016)."""

    begin_sql: ClassVar[str] = "BEGIN;"
    commit_sql: ClassVar[str] = "COMMIT;"
    rollback_sql: ClassVar[str] = "ROLLBACK;"

    @abstractmethod
    def read_only_prelude(self) -> str:
        """SQL that makes the rest of the request read-only without a transaction (ADR-0005)."""

    @abstractmethod
    def sql_server_info(self) -> str:
        """One row: current database, current user, server version, sql_mode (or NULL)."""

    @abstractmethod
    def sql_list_databases(self) -> str: ...

    @abstractmethod
    def sql_list_schemas(self) -> str: ...

    @abstractmethod
    def sql_list_tables(self, schema: str | None) -> str:
        """Columns: schema, name, type, estimated_rows, comment, engine."""

    @abstractmethod
    def sql_describe_table(self, table: str, schema: str | None) -> list[str]:
        """Statements for: table info, columns, indexes, foreign keys (in this order).

        Table info: schema, name, type, comment, engine. Columns: name, type, nullable,
        default, comment, extra. Indexes: name, primary, unique, columns, definition. Foreign
        keys: name, columns, ref_schema, ref_table, ref_columns. Booleans are 't'/'f' and
        column lists are JSON arrays, so that the service does not depend on the dialect.
        For drivers without schemas, `schema` is the database (ADR-0018).
        """

    @abstractmethod
    def sql_explain(self, sql: str, analyze: bool, flavor: Flavor | None = None) -> str: ...

    def sql_engines(self, database: str | None, tables: list[tuple[str | None, str]]) -> str:
        """Rows (database, table, engine, table type, trigger count) for the given tables.

        `tables` are (database or None, table) pairs; None means `database`, or the current one.
        Only for dialects with `transactional_engines`.
        """
        raise NotImplementedError

    def flavor_of(self, version: str) -> Flavor:
        """The server flavor from the version string of `sql_server_info()`."""
        return "postgres"

    @staticmethod
    def quote_literal(value: str) -> str:
        """Standard SQL string literal."""
        return "'" + value.replace("'", "''") + "'"
