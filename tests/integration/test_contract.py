"""Tool scenarios shared by all backends (RFC-0003). Differences come from the backend spec."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from mcp.client import Client

from adminer_mcp.client import State
from adminer_mcp.config import Config
from adminer_mcp.errors import AdminerMcpError, AuthError, PolicyError
from adminer_mcp.server import create_server
from adminer_mcp.service import AdminerService

from .backends import ADMINER_URL, Backend
from .conftest import clean


def only(result: dict[str, Any]) -> dict[str, Any]:
    [statement] = result["statements"]
    assert isinstance(statement, dict)
    return statement


async def count_log(service: AdminerService, backend: Backend) -> int:
    result = await service.query(
        f"SELECT count(*) FROM {backend.log_table}", "admin", None, None, None
    )
    return int(only(result)["rows"][0][0])


def run(service: AdminerService, sql: str, profile: str, **flags: bool) -> Any:
    return service.execute(
        sql,
        flags.get("allow_full_table", False),
        flags.get("atomic", False),
        flags.get("dry_run", False),
        profile,
        None,
        None,
        None,
    )


class TestMetadata:
    async def test_list_profiles(self, service: AdminerService) -> None:
        profiles = {p["name"]: p for p in service.list_profiles()}
        assert profiles["reader"]["default"]
        assert profiles["admin"]["allow_ddl"]
        assert "password" not in profiles["reader"]

    async def test_list_databases(self, service: AdminerService, backend: Backend) -> None:
        result = await service.list_databases(None, None)
        assert result["databases"] == backend.databases

    async def test_list_tables(self, service: AdminerService, backend: Backend) -> None:
        tables = (await service.list_tables(None, None, None))["tables"]
        by_name = {t["name"]: t for t in tables if t["schema"] in ("public", "app")}
        assert by_name["open_orders"]["type"] == "view"
        assert by_name["open_orders"]["estimated_rows"] is None
        assert by_name["customers"]["comment"] == "Customers of the shop"
        estimate = by_name["big"]["estimated_rows"]
        if backend.exact_estimates:
            assert estimate == 1500
        else:
            assert 1000 <= estimate <= 2000  # InnoDB statistics are estimates

    async def test_describe_table(self, service: AdminerService, backend: Backend) -> None:
        table = await service.describe_table("orders", None, None, None)
        assert table["schema"] == backend.references_schema and table["type"] == "table"
        columns = {c["name"]: c for c in table["columns"]}
        assert columns["amount"]["type"] == backend.amount_type
        assert columns["note"]["comment"] == "Free text"
        assert not columns["status"]["nullable"] and columns["note"]["nullable"]
        assert columns["status"]["default"] == backend.status_default
        assert columns["note"]["default"] is None
        assert table["primary_key"] == ["id"]
        assert {i["name"] for i in table["indexes"]} == backend.indexes
        [fk] = table["foreign_keys"]
        assert fk["columns"] == ["customer_id"]
        assert fk["references"] == {
            "schema": backend.references_schema,
            "table": "customers",
            "columns": ["id"],
        }

    async def test_describe_table_with_prefix(
        self, service: AdminerService, backend: Backend
    ) -> None:
        name, schema = backend.prefixed_table
        # MySQL: the prefix is the database, so it works without one in the profile.
        profile = "nodb" if backend.is_mysql else None
        table = await service.describe_table(name, profile, None, None)
        assert table["schema"] == schema and table["primary_key"] == ["id"]

    async def test_describe_unknown_table(self, service: AdminerService) -> None:
        with pytest.raises(AdminerMcpError, match="'nope' was not found"):
            await service.describe_table("nope", None, None, None)


class TestQuery:
    async def test_values(self, service: AdminerService) -> None:
        result = await service.query(
            "SELECT id, note, payload, code FROM orders ORDER BY id", None, None, None, None
        )
        statement = only(result)
        assert statement["kind"] == "result_set"
        assert [c["name"] for c in statement["columns"]] == ["id", "note", "payload", "code"]
        rows = statement["rows"]
        assert rows[0][1] is None and rows[1][1] == ""
        assert rows[2][1] == "line 1\nline 2\n\ttabbed"
        assert rows[3][1] == '<i>NULL</i> & <b>bold</b> "quoted"'
        assert rows[0][2] == {"binary_bytes": 4}
        assert rows[0][3] == "ABC"
        assert clean(result["warnings"]) == []

    async def test_unicode(self, service: AdminerService) -> None:
        result = await service.query("SELECT name FROM customers WHERE id = 3", *[None] * 4)
        assert only(result)["rows"] == [["Příliš žluťoučký kůň 🐎"]]

    async def test_more_rows_than_returned_warns(self, service: AdminerService) -> None:
        result = await service.query("SELECT * FROM big", None, None, None, 5)
        statement = only(result)
        assert statement["returned_rows"] == 5
        assert statement["total_rows"] == 1500
        assert statement["truncated"]
        [warning] = clean(result["warnings"])
        assert "Add LIMIT" in warning

    async def test_limit_in_sql_does_not_warn(self, service: AdminerService) -> None:
        result = await service.query("SELECT * FROM big LIMIT 5", None, None, None, 5)
        assert clean(result["warnings"]) == []

    async def test_no_database_and_other_database(
        self, service: AdminerService, backend: Backend
    ) -> None:
        result = await service.query(backend.current_database_sql, "nodb", None, None, None)
        assert only(result)["rows"] == [[backend.no_database_value]]
        result = await service.query(backend.current_database_sql, None, "other", None, None)
        assert only(result)["rows"] == [["other"]]

    async def test_several_statements_and_error(
        self, service: AdminerService, backend: Backend
    ) -> None:
        result = await service.query(
            "SELECT 1 AS a FROM big WHERE 1 = 0; SELECT * FROM nope; SELECT 3",
            None, None, None, None,
        )  # fmt: skip
        kinds = [s["kind"] for s in result["statements"]]
        assert kinds == ["empty", "error"]
        assert backend.missing_table_error in result["statements"][1]["error"]
        assert any("statements 3-3 did not run" in w for w in result["warnings"])

    async def test_write_is_rejected_before_sending(
        self, service: AdminerService, backend: Backend
    ) -> None:
        with pytest.raises(PolicyError, match="Use the execute tool"):
            await service.query(
                f"DELETE FROM {backend.log_table} WHERE id = 1", None, None, None, None
            )

    async def test_read_only_guard_stops_write_in_function(
        self, service: AdminerService, backend: Backend
    ) -> None:
        before = await count_log(service, backend)
        result = await service.query("SELECT archive_orders()", "writer", None, None, None)
        statement = only(result)
        assert statement["kind"] == "error"
        assert backend.read_only_error in statement["error"]
        assert await count_log(service, backend) == before

    async def test_explain(self, service: AdminerService) -> None:
        plan = only(await service.explain("SELECT * FROM orders", False, None, None, None))
        assert plan["kind"] == "result_set" and plan["rows"]
        analyzed = only(await service.explain("SELECT * FROM orders", True, None, None, None))
        assert analyzed["kind"] == "result_set" and analyzed["rows"]
        with pytest.raises(PolicyError):
            await service.explain("DELETE FROM orders WHERE id = 1", True, None, None, None)


class TestExecute:
    async def test_read_only_profile(self, service: AdminerService, backend: Backend) -> None:
        with pytest.raises(PolicyError, match="'reader' is read only"):
            await run(service, f"INSERT INTO {backend.log_table} (message) VALUES ('x')", "reader")

    async def test_insert(self, service: AdminerService, backend: Backend) -> None:
        before = await count_log(service, backend)
        result = await run(
            service, f"INSERT INTO {backend.log_table} (message) VALUES ('it')", "writer"
        )
        assert only(result)["affected_rows"] == 1
        assert result["transaction"] == {
            "mode": "none",
            "outcome": "none",
            "failed_statement": None,
        }
        assert await count_log(service, backend) == before + 1

    async def test_delete_without_where_is_rejected(
        self, service: AdminerService, backend: Backend
    ) -> None:
        with pytest.raises(PolicyError, match="changes every row of"):
            await run(service, f"DELETE FROM {backend.log_table}", "writer")

    async def test_dry_run(self, service: AdminerService) -> None:
        result = await run(
            service, "UPDATE orders SET status = 'dry' WHERE id = 1", "writer", dry_run=True
        )
        assert [s["index"] for s in result["statements"]] == [1]
        assert only(result)["affected_rows"] == 1
        assert result["transaction"]["outcome"] == "dry_run_rolled_back"
        check = await service.query("SELECT status FROM orders WHERE id = 1", *[None] * 4)
        assert only(check)["rows"] == [["new"]]

    async def test_ddl_needs_allow_ddl(self, service: AdminerService) -> None:
        with pytest.raises(PolicyError, match="needs allow_ddl"):
            await run(service, "CREATE TABLE x (a int)", "writer")

    async def test_atomic_failure_saves_nothing(
        self, service: AdminerService, backend: Backend
    ) -> None:
        before = await count_log(service, backend)
        result = await run(
            service,
            f"INSERT INTO {backend.log_table} (message) VALUES ('atomic');"
            f" INSERT INTO {backend.log_table} (id, message) VALUES (1, 'duplicate key')",
            "writer",
            atomic=True,
        )
        assert result["transaction"] == {
            "mode": "atomic",
            "outcome": "rolled_back",
            "failed_statement": 2,
        }
        assert await count_log(service, backend) == before

    async def test_atomic_success(self, service: AdminerService, backend: Backend) -> None:
        before = await count_log(service, backend)
        result = await run(
            service,
            f"INSERT INTO {backend.log_table} (message) VALUES ('a1');"
            f" INSERT INTO {backend.log_table} (message) VALUES ('a2') -- trailing comment",
            "writer",
            atomic=True,
        )
        assert [s["index"] for s in result["statements"]] == [1, 2]
        assert result["transaction"]["outcome"] == "committed"
        assert clean(result["warnings"]) == []
        assert await count_log(service, backend) == before + 2

    async def test_begin_without_commit_is_rolled_back_by_adminer(
        self, service: AdminerService, backend: Backend
    ) -> None:
        before = await count_log(service, backend)
        result = await run(
            service, f"BEGIN; INSERT INTO {backend.log_table} (message) VALUES ('lost')", "writer"
        )
        assert result["transaction"]["mode"] == "explicit"
        assert result["transaction"]["outcome"] == "rolled_back_by_adminer"
        assert any("without COMMIT" in w for w in result["warnings"])
        assert any("rolled back an unfinished transaction" in w for w in result["warnings"])
        assert await count_log(service, backend) == before

    async def test_explicit_commit(self, service: AdminerService, backend: Backend) -> None:
        before = await count_log(service, backend)
        result = await run(
            service,
            f"BEGIN; INSERT INTO {backend.log_table} (message) VALUES ('kept'); COMMIT",
            "writer",
        )
        assert result["transaction"]["outcome"] == "committed"
        assert await count_log(service, backend) == before + 1

    async def test_autocommit_partial_failure(
        self, service: AdminerService, backend: Backend
    ) -> None:
        before = await count_log(service, backend)
        result = await run(
            service,
            f"INSERT INTO {backend.log_table} (message) VALUES ('kept'); INSERT INTO nope"
            f" VALUES (1); INSERT INTO {backend.log_table} (message) VALUES ('not run')",
            "writer",
        )
        assert result["transaction"]["failed_statement"] == 2
        assert any("stay applied" in w for w in result["warnings"])
        assert await count_log(service, backend) == before + 1


class TestSession:
    async def test_wrong_password(self, service: AdminerService, backend: Backend) -> None:
        for _ in range(2):
            with pytest.raises(AuthError, match=backend.wrong_password_error):
                await service.query("SELECT 1", "wrong", None, None, None)
        [profile] = [p for p in service.list_profiles() if p["name"] == "wrong"]
        assert profile["state"] == State.AUTH_FAILED

    async def test_shutdown_logs_out(self, config: Config, backend: Backend) -> None:
        service = AdminerService(config)
        await service.query("SELECT 1", None, None, None, None)
        client = service._clients["reader"]
        cookies = {
            c.name: c.value or "" for c in client._http.cookies.jar if c.name != "adminer_lang"
        }
        token = client._token
        assert token is not None
        await service.shutdown()
        async with httpx.AsyncClient(cookies=cookies) as http:
            response = await http.post(
                ADMINER_URL,
                params=backend.url_params("reader"),
                data={"query": "SELECT 1", "limit": "1", "token": token},
            )
        assert "auth[password]" in response.text  # the old session no longer works

    async def test_server_info(self, service: AdminerService, backend: Backend) -> None:
        info = await service.server_info(None)
        assert info["database"] == "app" and info["user"].startswith("reader")
        assert info["flavor"] == {"pgsql": "postgres"}.get(backend.name, backend.name)


class TestMcpLayer:
    async def test_tools_and_calls(self, config: Config) -> None:
        async with Client(create_server(config)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert set(tools) == {
                "list_profiles", "list_databases", "list_schemas", "list_tables",
                "describe_table", "query", "explain", "reconnect", "execute",
            }  # fmt: skip
            assert tools["query"].annotations is not None
            assert tools["query"].annotations.read_only_hint
            result = await client.call_tool("query", {"sql": "SELECT 1 AS one"})
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content["statements"][0]["rows"] == [["1"]]
            error = await client.call_tool("query", {"sql": "DROP TABLE orders"})
            assert error.is_error
            assert "Use the execute tool" in error.content[0].text  # type: ignore[union-attr]

    async def test_execute_is_hidden_without_write_profiles(self, config: Config) -> None:
        read_only = Config(default_profile="reader", profiles={"reader": config.profiles["reader"]})
        async with Client(create_server(read_only)) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert "execute" not in names
