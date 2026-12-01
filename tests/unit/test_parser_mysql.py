"""Parser tests over the MySQL and MariaDB fixtures (MySQLi and PDO_MySQL, every version)."""

from __future__ import annotations

import pytest

from adminer_mcp import parser
from adminer_mcp.models import Affected, Binary, Column, Empty, ResultSet, StatementError
from tests.fixture_sets import MYSQL_BACKENDS, FixtureSet, fixture_params


@pytest.fixture(params=fixture_params(*MYSQL_BACKENDS))
def fx(request: pytest.FixtureRequest) -> FixtureSet:
    fixture_set: FixtureSet = request.param
    return fixture_set


def result_set(fx: FixtureSet, page_name: str, index: int = 0) -> ResultSet:
    outcome = parser.parse_sql_page(fx.load(page_name)).statements[index].outcome
    assert isinstance(outcome, ResultSet)
    return outcome


class TestPageState:
    def test_login_failed(self, fx: FixtureSet) -> None:
        html = fx.load("login_failed")
        assert parser.is_login_page(html)
        [error] = parser.page_errors(html)
        assert "Access denied for user 'reader'@" in error

    def test_logged_in(self, fx: FixtureSet) -> None:
        html = fx.load("logged_in")
        assert not parser.is_login_page(html)
        assert parser.extract_version(html) == fx.version
        assert parser.extract_token(html)

    def test_session_and_csrf(self, fx: FixtureSet) -> None:
        assert parser.is_login_page(fx.load("session_expired"))
        assert parser.is_login_page(fx.load("logout"))
        [error] = parser.page_errors(fx.load("csrf_invalid"))
        assert error.startswith("Invalid CSRF token")


class TestSqlPage:
    def test_values(self, fx: FixtureSet) -> None:
        outcome = result_set(fx, "sql_values")
        rows = outcome.rows
        assert [row[0] for row in rows] == ["1", "2", "3", "4"]
        assert rows[0][1] is None and rows[1][1] == ""
        assert rows[2][1] == "line 1\nline 2\n\ttabbed"
        assert rows[3][1] == '<i>NULL</i> & <b>bold</b> "quoted"'
        assert rows[0][2] == "2026-11-25 10:00:00"
        assert rows[0][3] == '{"a": 1, "b": [1, 2]}'
        assert rows[0][4] == Binary(size=4)  # X'deadbeef'
        assert rows[1][4] == "abc"
        assert rows[3][5] == "Příliš žluťoučký kůň 🐎"
        assert rows[0][6] == "alice@example.com"
        assert rows[3][6] == "https://example.com/profile"
        assert rows[0][7] is None and rows[0][8] == "" and rows[0][9] == "2"

    def test_columns(self, fx: FixtureSet) -> None:
        columns = result_set(fx, "sql_values").columns
        # PDO_MySQL reports no source table and cannot tell TEXT from BLOB (RFC-0002, P2).
        table = None if fx.pdo else "orders"
        assert columns[0] == Column(name="id", type="bigint", table=table)
        assert columns[1].type == ("blob" if fx.pdo else "text")
        assert columns[4].type == "blob"

    def test_mixed(self, fx: FixtureSet) -> None:
        page = parser.parse_sql_page(fx.load("sql_mixed"))
        first, second, third, _, fifth = (s.outcome for s in page.statements)
        assert isinstance(first, ResultSet)
        assert len(first.rows) == 2 and first.total_rows == 4
        assert first.rows[0][2] == "12345678901234567890.0123456789"
        assert first.rows[0][5:] == ["ABC", "x,y"]
        assert isinstance(second, Empty)
        assert isinstance(third, Affected)
        assert isinstance(fifth, StatementError)
        assert fifth.message == "Table 'app.nope' doesn't exist"  # "(1146)" is removed
        # MySQLi: Adminer cannot tell that a transaction is open and prints no marker
        # (ADR-0017). PDO_MySQL asks the connection, so the marker is there (RFC-0002, P1).
        assert page.adminer_rolled_back == fx.pdo

    def test_adminer_rollback_marker(self, fx: FixtureSet) -> None:
        page = parser.parse_sql_page(fx.load("sql_adminer_rollback"))
        assert page.adminer_rolled_back == fx.pdo
        outcome = page.statements[1].outcome
        assert isinstance(outcome, Affected) and outcome.affected_rows == 1

    def test_limit_footer(self, fx: FixtureSet) -> None:
        outcome = result_set(fx, "sql_big")
        assert len(outcome.rows) == 5 and outcome.total_rows == 1500

    def test_affected(self, fx: FixtureSet) -> None:
        outcomes = [s.outcome for s in parser.parse_sql_page(fx.load("sql_affected")).statements]
        assert [o.affected_rows for o in outcomes if isinstance(o, Affected)] == [0, 2, 1, 0, 0]

    def test_warning_does_not_replace_the_result(self, fx: FixtureSet) -> None:
        first, second = parser.parse_sql_page(fx.load("sql_warning")).statements
        assert isinstance(first.outcome, ResultSet)
        assert first.outcome.columns[0].name == "n" and first.outcome.rows == [["0"]]
        assert first.warnings == "Warning 1292: Truncated incorrect INTEGER value: 'abc'"
        assert isinstance(second.outcome, ResultSet) and second.outcome.rows == [["2"]]
        # MariaDB keeps the previous warnings for a statement without tables.
        if not fx.mariadb:
            assert second.warnings is None

    def test_rollback_warning(self, fx: FixtureSet) -> None:
        rollback = parser.parse_sql_page(fx.load("sql_rollback_warning")).statements[2]
        assert isinstance(rollback.outcome, Affected)
        assert rollback.warnings is not None and rollback.warnings.startswith("Warning 1196:")

    def test_read_only_violation(self, fx: FixtureSet) -> None:
        outcome = parser.parse_sql_page(fx.load("sql_read_only_violation")).statements[1].outcome
        assert isinstance(outcome, StatementError)
        assert "READ ONLY transaction" in outcome.message

    def test_executable_comment_is_a_statement(self, fx: FixtureSet) -> None:
        # Adminer runs /*! … */ (RFC-0002, F6); the classifier must reject it.
        page = parser.parse_sql_page(fx.load("sql_executable_comment"))
        assert [s.index for s in page.statements] == [1, 2]

    def test_comment_only(self, fx: FixtureSet) -> None:
        [statement] = parser.parse_sql_page(fx.load("sql_comment_only")).statements
        assert isinstance(statement.outcome, ResultSet)

    def test_call_with_several_results(self, fx: FixtureSet) -> None:
        [statement] = parser.parse_sql_page(fx.load("sql_call")).statements
        if fx.pdo:
            # Adminer with PDO_MySQL cannot read several result sets of CALL.
            assert isinstance(statement.outcome, StatementError)
            assert "pending result sets" in statement.outcome.message
            return
        assert isinstance(statement.outcome, ResultSet)
        assert statement.outcome.rows == [["1"]]
        assert statement.dropped_results == 2  # the second result set and "Query executed OK"

    def test_syntax_error_and_no_database(self, fx: FixtureSet) -> None:
        [statement] = parser.parse_sql_page(fx.load("sql_syntax_error")).statements
        assert isinstance(statement.outcome, StatementError)
        assert statement.outcome.message.startswith("Syntax error near 'SELEC 1'")
        assert result_set(fx, "sql_no_db").rows == [[None]]
