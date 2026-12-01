"""MySQL and MariaDB scenarios (RFC-0002): guard, warnings, engines, silent rollback."""

from __future__ import annotations

import pytest

from adminer_mcp.errors import PolicyError, UnsupportedError
from adminer_mcp.service import AdminerService

from .backends import Backend
from .conftest import clean
from .test_contract import only, run

BACKENDS = {"mysql", "mariadb"}


async def count(service: AdminerService, table: str) -> int:
    result = await service.query(f"SELECT COUNT(*) FROM {table}", "admin", None, None, None)
    return int(only(result)["rows"][0][0])


class TestMetadata:
    async def test_no_schemas(self, service: AdminerService) -> None:
        with pytest.raises(UnsupportedError, match="no schemas"):
            await service.list_schemas(None, None)
        with pytest.raises(UnsupportedError, match="does not support schemas"):
            await service.query("SELECT 1", None, "app", "app", None)

    async def test_list_tables_needs_a_database(self, service: AdminerService) -> None:
        with pytest.raises(PolicyError, match="needs a database"):
            await service.list_tables("nodb", None, None)
        tables = (await service.list_tables("nodb", "app", None))["tables"]
        engines = {t["name"]: t["engine"] for t in tables}
        assert engines["mylog"] == "MyISAM" and engines["log"] == "InnoDB"
        assert engines["open_orders"] is None

    async def test_describe_extra_and_engine(self, service: AdminerService) -> None:
        table = await service.describe_table("orders", None, None, None)
        assert table["engine"] == "InnoDB"
        columns = {c["name"]: c for c in table["columns"]}
        assert columns["id"]["extra"] == "auto_increment"
        assert columns["amount"]["extra"] is None
        index = next(i for i in table["indexes"] if i["name"] == "orders_customer_status_idx")
        assert index["columns"] == ["customer_id", "status(5)"]
        assert index["definition"] == "BTREE"


class TestQuery:
    async def test_warning_keeps_the_rows(self, service: AdminerService) -> None:
        result = await service.query("SELECT CAST('abc' AS SIGNED) AS n", *[None] * 4)
        statement = only(result)
        assert statement["rows"] == [["0"]]
        assert "1292" in statement["warnings"]

    async def test_read_only_guard_stops_write_to_myisam(self, service: AdminerService) -> None:
        before = await count(service, "mylog")
        result = await service.query("SELECT archive_myisam()", "writer", None, None, None)
        assert only(result)["kind"] == "error"
        assert await count(service, "mylog") == before

    @pytest.mark.parametrize(
        "sql",
        [
            "SET @@session.transaction_read_only = 0; SELECT archive_orders()",
            "SET GLOBAL max_connections = 100",
            "SELECT 1; /*!50000 SELECT archive_orders() */",
            "USE other",
        ],
    )
    async def test_guard_bypasses_are_rejected(self, service: AdminerService, sql: str) -> None:
        with pytest.raises(PolicyError):
            await service.query(sql, "writer", None, None, None)

    async def test_describe_and_show(self, service: AdminerService) -> None:
        result = await service.query("DESCRIBE orders; SHOW TABLES", *[None] * 4)
        assert [s["kind"] for s in result["statements"]] == ["result_set", "result_set"]

    async def test_explain_analyze_per_flavor(
        self, service: AdminerService, backend: Backend
    ) -> None:
        analyzed = only(await service.explain("SELECT * FROM orders", True, None, None, None))
        if backend.name == "mariadb":
            assert "r_rows" in [c["name"] for c in analyzed["columns"]]
        else:
            assert "actual time" in analyzed["rows"][0][0]


class TestExecute:
    async def test_replace(self, service: AdminerService) -> None:
        result = await run(
            service, "REPLACE INTO log (id, message) VALUES (1, 'created')", "writer"
        )
        assert only(result)["kind"] == "affected"

    async def test_autocommit_off_is_rolled_back(self, service: AdminerService) -> None:
        before = await count(service, "log")
        result = await run(
            service, "SET autocommit = 0; INSERT INTO log (message) VALUES ('lost')", "writer"
        )
        assert result["transaction"]["outcome"] == "rolled_back_by_adminer"
        assert await count(service, "log") == before

    async def test_dry_run_rejects_myisam_before_running(self, service: AdminerService) -> None:
        before = await count(service, "mylog")
        with pytest.raises(PolicyError, match="MyISAM engine, which does not roll back"):
            await run(service, "INSERT INTO mylog (message) VALUES ('x')", "writer", dry_run=True)
        with pytest.raises(PolicyError, match="is a view"):
            await run(
                service, "UPDATE open_orders SET note = 'x' WHERE id = 1", "writer", atomic=True
            )
        with pytest.raises(PolicyError, match="was not found"):
            await run(service, "INSERT INTO nope VALUES (1)", "writer", dry_run=True)
        assert await count(service, "mylog") == before

    async def test_dry_run_through_a_trigger_reports_incomplete_rollback(
        self, service: AdminerService
    ) -> None:
        before = await count(service, "mylog")
        sql = "UPDATE audited SET value = value + 1 WHERE id = 1"
        # MySQL shows triggers in information_schema only with the TRIGGER privilege: the
        # warning before the run needs it, the check after the run (warning 1196) does not.
        result = await run(service, sql, "admin", dry_run=True)
        assert any("Triggers on" in w for w in result["warnings"])
        statement = only(result)
        if statement["kind"] == "error":
            # With enforce_gtid_consistency (on in the MySQL 9.7 image) the server refuses to
            # mix transactional and non-transactional changes in one transaction.
            assert "GTID consistency" in statement["error"]
            assert result["transaction"]["outcome"] == "rolled_back"
            assert await count(service, "mylog") == before
            return
        assert result["transaction"]["outcome"] == "rollback_incomplete"
        result = await run(service, sql, "writer", dry_run=True)
        assert result["transaction"]["outcome"] == "rollback_incomplete"
        assert any("rollback was incomplete" in w for w in result["warnings"])
        # The documented limit of ADR-0016: the trigger's MyISAM write stays.
        assert await count(service, "mylog") == before + 2
        value = await service.query("SELECT value FROM audited WHERE id = 1", *[None] * 4)
        assert only(value)["rows"] == [["0"]]

    async def test_failed_dry_run_warns_that_the_rollback_is_not_verified(
        self, service: AdminerService
    ) -> None:
        # After an error, Adminer rolls back itself and prints no warning 1196 (ADR-0016).
        result = await run(
            service, "UPDATE orders SET status = 'x' WHERE id = 1; SELECT * FROM nope", "writer",
            dry_run=True,
        )  # fmt: skip
        assert result["transaction"]["outcome"] == "rolled_back"
        assert any("cannot be detected" in w for w in result["warnings"])

    async def test_ddl_is_rejected_in_dry_run(self, service: AdminerService) -> None:
        with pytest.raises(PolicyError, match="commits implicitly"):
            await run(service, "CREATE TABLE dry_table (a int)", "admin", dry_run=True)

    async def test_call_with_several_results(
        self, service: AdminerService, backend: Backend
    ) -> None:
        result = await run(service, "CALL two_results()", "admin")
        statement = only(result)
        if backend.pdo:
            # Adminer with PDO_MySQL cannot read several result sets of CALL.
            assert statement["kind"] == "error"
            return
        assert statement["rows"] == [["1"]]
        assert any("2 more result(s)" in w for w in clean(result["warnings"]))
