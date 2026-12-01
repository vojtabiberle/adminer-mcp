"""PostgreSQL-only scenarios: schemas, RETURNING, transactional DDL, notices."""

from __future__ import annotations

import pytest

from adminer_mcp.errors import AdminerPageError
from adminer_mcp.service import AdminerService

from .test_contract import only, run

BACKENDS = {"pgsql"}


class TestSchemas:
    async def test_list_schemas(self, service: AdminerService) -> None:
        assert (await service.list_schemas(None, None))["schemas"] == ["audit", "public"]

    async def test_list_tables_of_one_schema(self, service: AdminerService) -> None:
        audit = (await service.list_tables(None, None, "audit"))["tables"]
        assert [t["name"] for t in audit] == ["log"]
        assert audit[0]["engine"] is None

    async def test_schema_parameter(self, service: AdminerService) -> None:
        result = await service.query(
            "SELECT message FROM log WHERE id = 1", None, "app", "audit", None
        )
        assert only(result)["rows"] == [["created"]]

    async def test_unknown_schema(self, service: AdminerService) -> None:
        with pytest.raises(AdminerPageError, match="Schema 'nope' does not exist"):
            await service.query("SELECT 1", None, "app", "nope", None)


class TestPostgres:
    async def test_insert_returning(self, service: AdminerService) -> None:
        result = await run(
            service, "INSERT INTO audit.log (message) VALUES ('it') RETURNING message", "writer"
        )
        assert only(result)["rows"] == [["it"]]

    async def test_dry_run_returning(self, service: AdminerService) -> None:
        result = await run(
            service,
            "UPDATE orders SET status = 'dry' WHERE id = 1 RETURNING status",
            "writer",
            dry_run=True,
        )
        assert only(result)["rows"] == [["dry"]]

    async def test_dry_run_ddl(self, service: AdminerService) -> None:
        result = await run(
            service,
            "CREATE TABLE dry_table (a int); INSERT INTO dry_table VALUES (1)",
            "admin",
            dry_run=True,
        )
        assert result["transaction"]["outcome"] == "dry_run_rolled_back"
        tables = (await service.list_tables("admin", None, "public"))["tables"]
        assert "dry_table" not in {t["name"] for t in tables}

    async def test_explain_plan(self, service: AdminerService) -> None:
        plan = only(await service.explain("SELECT * FROM orders", False, None, None, None))
        assert plan["columns"][0]["name"] == "QUERY PLAN"
        analyzed = only(await service.explain("SELECT * FROM orders", True, None, None, None))
        assert any("actual time" in row[0] for row in analyzed["rows"])

    async def test_notice_is_a_statement_warning(self, service: AdminerService) -> None:
        result = await run(
            service, "DO $$ BEGIN RAISE NOTICE 'hello'; END $$; SELECT 1 AS one", "admin"
        )
        first = result["statements"][0]
        # PDO_PgSQL does not expose notices.
        assert first.get("warnings") in ("NOTICE:  hello", None)
