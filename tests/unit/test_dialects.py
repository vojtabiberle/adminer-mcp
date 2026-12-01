from __future__ import annotations

import pytest

from adminer_mcp.dialects import get_dialect
from adminer_mcp.errors import UnsupportedError


def test_registered_dialects() -> None:
    assert get_dialect("pgsql").read_only_prelude() == "SET default_transaction_read_only = on;"
    assert get_dialect("server").read_only_prelude() == "SET SESSION TRANSACTION READ ONLY;"


def test_unsupported_driver() -> None:
    with pytest.raises(UnsupportedError, match=r"'sqlite' is not supported yet\. Supported: pgsql"):
        get_dialect("sqlite")


def test_literals_are_quoted() -> None:
    dialect = get_dialect("pgsql")
    assert dialect.quote_literal("o'brien") == "'o''brien'"
    sql = dialect.sql_list_tables("x' OR '1'='1")
    assert "n.nspname = 'x'' OR ''1''=''1'" in sql
    [table_info, *_] = dialect.sql_describe_table("t'", "s")
    assert "quote_ident('s') || '.' || quote_ident('t''')" in table_info


def test_mysql_literals_escape_backslashes() -> None:
    dialect = get_dialect("server")
    # Safe with and without NO_BACKSLASH_ESCAPES: no way to end the literal early.
    assert dialect.quote_literal("a\\' OR 1=1 -- ") == "'a\\\\'' OR 1=1 -- '"
    [table_info, *_] = dialect.sql_describe_table("t'", "db")
    assert "table_schema = 'db' AND table_name = 't'''" in table_info
    assert "table_schema = DATABASE()" in dialect.sql_list_tables(None)


def test_mysql_explain_per_flavor() -> None:
    dialect = get_dialect("server")
    assert dialect.flavor_of("8.4.13") == "mysql"
    assert dialect.flavor_of("11.8.2-MariaDB-ubu2404") == "mariadb"
    assert dialect.sql_explain("SELECT 1", False, "mariadb") == "EXPLAIN SELECT 1"
    assert dialect.sql_explain("SELECT 1", True, "mysql") == "EXPLAIN ANALYZE SELECT 1"
    assert dialect.sql_explain("SELECT 1", True, "mariadb") == "ANALYZE SELECT 1"


def test_mysql_engine_check_sql() -> None:
    sql = get_dialect("server").sql_engines("app", [(None, "orders"), ("other", "t'")])
    assert "(t.table_schema = 'app' AND t.table_name = 'orders')" in sql
    assert "(t.table_schema = 'other' AND t.table_name = 't''')" in sql
