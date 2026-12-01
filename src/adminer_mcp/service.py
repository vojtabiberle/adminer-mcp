"""Tool logic without the MCP layer (docs/tools.md)."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from adminer_mcp.client import AdminerClient
from adminer_mcp.config import Config, Profile
from adminer_mcp.dialects import Dialect, Flavor, get_dialect
from adminer_mcp.errors import AdminerMcpError, PolicyError, UnsupportedError
from adminer_mcp.models import (
    Affected,
    Binary,
    Cell,
    Empty,
    ResultSet,
    ServerInfo,
    SqlPage,
    Statement,
    StatementError,
)
from adminer_mcp.safety import (
    Classification,
    ExecuteMode,
    check_execute,
    check_query,
    classify,
    transaction_open_at_end,
)

logger = logging.getLogger(__name__)

SHUTDOWN_TIMEOUT = 10.0
"""Upper bound for logging out all profiles on shutdown (each logout has its own 5 s timeout)."""

MAX_OUTPUT_CHARS = 200_000
"""Approximate upper bound for the rows of one tool result."""

_NOT_ROLLED_BACK = "1196"
"""MySQL warning: "Some non-transactional changed tables couldn't be rolled back"."""


@dataclass(frozen=True)
class Target:
    profile: Profile
    dialect: Dialect
    database: str | None
    schema: str | None


class AdminerService:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._clients: dict[str, AdminerClient] = {}

    # -- plumbing -------------------------------------------------------------

    def _client(self, profile: Profile) -> AdminerClient:
        client = self._clients.get(profile.name)
        if client is None:
            client = AdminerClient(profile, get_dialect(profile.driver))
            self._clients[profile.name] = client
        return client

    def _target(self, profile: str | None, database: str | None, schema: str | None) -> Target:
        resolved = self.config.get(profile)
        dialect = get_dialect(resolved.driver)
        database = database or resolved.database
        schema = schema or resolved.schema_name
        if schema and not dialect.supports_schemas:
            raise UnsupportedError(f"The {dialect.adminer_driver} driver does not support schemas.")
        if schema and not database:
            raise PolicyError("A schema applies only together with a database: set database too.")
        return Target(resolved, dialect, database, schema)

    def _max_rows(self, profile: Profile, max_rows: int | None) -> int:
        if max_rows is None:
            return profile.max_rows
        if max_rows < 1:
            raise PolicyError("max_rows must be at least 1.")
        return min(max_rows, profile.max_rows_limit)

    async def _run(self, target: Target, sql: str, limit: int) -> tuple[SqlPage, list[str]]:
        client = self._client(target.profile)
        page = await client.run_sql(
            sql, database=target.database, schema=target.schema, limit=limit
        )
        warnings = [client.version_warning] if client.version_warning else []
        return page, warnings

    async def _read(
        self, target: Target, sql: str, limit: int
    ) -> tuple[list[Statement], list[str]]:
        """Run read SQL behind the read-only session guard (ADR-0005)."""
        prelude = target.dialect.read_only_prelude()
        page, warnings = await self._run(target, f"{prelude}\n{sql}", limit)
        if not page.statements:
            raise AdminerMcpError("Adminer returned no statement result.")
        guard = page.statements[0].outcome
        if isinstance(guard, StatementError):
            raise AdminerMcpError(f"The read-only guard failed: {guard.message}")
        statements = page.statements[1:]
        for statement in statements:
            statement.index -= 1
        return statements, warnings

    async def _server_info(self, target: Target) -> ServerInfo:
        """Server version, flavor and sql_mode, cached per login session (ADR-0015)."""
        client = self._client(target.profile)
        if client.server_info is None:
            plain = Target(target.profile, target.dialect, target.database, None)
            [statement], _ = await self._read(plain, target.dialect.sql_server_info(), limit=1)
            [[database, user, version, sql_mode]] = self._rows(statement)
            version_text = str(version)
            client.server_info = ServerInfo(
                database=database if isinstance(database, str) else None,
                user=user if isinstance(user, str) else None,
                version=version_text,
                sql_mode=sql_mode if isinstance(sql_mode, str) else None,
                flavor=target.dialect.flavor_of(version_text),
            )
        return client.server_info

    async def _check_backslashes(self, target: Target, sql: str) -> None:
        """With NO_BACKSLASH_ESCAPES, Adminer and the classifier split strings differently."""
        modes = target.dialect.split_sensitive_sql_modes
        if "\\" not in sql or not modes:
            return
        info = await self._server_info(target)
        active = sorted(modes & set((info.sql_mode or "").upper().split(",")))
        if active:
            raise PolicyError(
                f"The server runs with sql_mode {', '.join(active)}, where Adminer and the"
                " server split SQL with backslashes differently from the MCP server. Remove"
                " the backslashes (for example use CHAR(92) or a hex literal)."
            )

    async def server_info(self, profile: str | None) -> dict[str, Any]:
        """Server info of a profile (the `check` command)."""
        target = self._target(profile, None, None)
        self._client(target.profile).server_info = None
        info = await self._server_info(target)
        client = self._client(target.profile)
        return {
            "profile": target.profile.name,
            "adminer_version": client.version,
            "database": info.database,
            "user": info.user,
            "version": info.version,
            "flavor": info.flavor,
            "sql_mode": info.sql_mode,
            "warnings": [client.version_warning] if client.version_warning else [],
        }

    # -- tools ----------------------------------------------------------------

    def list_profiles(self) -> list[dict[str, Any]]:
        result = []
        for profile in self.config.profiles.values():
            client = self._clients.get(profile.name)
            result.append(
                {
                    "name": profile.name,
                    "description": profile.description,
                    "default": profile.name == self.config.default_profile,
                    "driver": profile.driver,
                    "server": profile.server,
                    "username": profile.username,
                    "database": profile.database,
                    "schema": profile.schema_name,
                    "allow_write": profile.allow_write,
                    "allow_ddl": profile.allow_ddl,
                    "state": client.state.value if client else "not_connected",
                    "adminer_version": client.version if client else None,
                }
            )
        return result

    async def list_databases(self, profile: str | None, database: str | None) -> dict[str, Any]:
        target = self._target(profile, database, None)
        rows = await self._metadata(target, target.dialect.sql_list_databases())
        return {"databases": [row[0] for row in rows]}

    async def list_schemas(self, profile: str | None, database: str | None) -> dict[str, Any]:
        target = self._target(profile, database, None)
        if not target.dialect.supports_schemas:
            raise UnsupportedError(f"The {target.dialect.adminer_driver} driver has no schemas.")
        rows = await self._metadata(target, target.dialect.sql_list_schemas())
        return {"database": target.database, "schemas": [row[0] for row in rows]}

    async def list_tables(
        self, profile: str | None, database: str | None, schema: str | None
    ) -> dict[str, Any]:
        target = self._target(profile, database, schema)
        if not target.dialect.supports_schemas and not target.database:
            raise PolicyError(
                f"list_tables needs a database for the {target.dialect.adminer_driver} driver:"
                " pass database (see list_databases)."
            )
        sql = target.dialect.sql_list_tables(target.schema)
        rows = await self._metadata(
            Target(target.profile, target.dialect, target.database, None), sql
        )
        tables = [
            {
                "schema": row[0],
                "name": row[1],
                "type": row[2],
                "estimated_rows": int(row[3]) if isinstance(row[3], str) else None,
                "comment": row[4],
                "engine": row[5],
            }
            for row in rows
        ]
        return {"database": target.database, "schema": target.schema, "tables": tables}

    async def describe_table(
        self, table: str, profile: str | None, database: str | None, schema: str | None
    ) -> dict[str, Any]:
        target = self._target(profile, database, schema)
        table_schema = target.schema
        if table_schema is None and "." in table:
            table_schema, table = table.split(".", 1)
        statements = target.dialect.sql_describe_table(table, table_schema)
        plain = Target(target.profile, target.dialect, target.database, None)
        results, _ = await self._read(plain, ";\n".join(statements), limit=10_000)
        rows = [self._rows(result) for result in results]
        if len(rows) != len(statements):
            raise AdminerMcpError("Adminer did not return all parts of the table description.")
        info, columns, indexes, foreign_keys = rows
        if not info:
            where = f"{table_schema}.{table}" if table_schema else table
            raise AdminerMcpError(
                f"Table {where!r} was not found in database {target.database or '(default)'!r}."
            )
        [(found_schema, name, kind, comment, engine)] = info
        index_list = [
            {
                "name": row[0],
                "primary": row[1] == "t",
                "unique": row[2] == "t",
                "columns": json.loads(str(row[3])),
                "definition": row[4],
            }
            for row in indexes
        ]
        primary_key: list[str] = next(
            (index["columns"] for index in index_list if index["primary"]), []
        )
        return {
            "schema": found_schema,
            "name": name,
            "type": kind,
            "comment": comment,
            "engine": engine,
            "columns": [
                {
                    "name": row[0],
                    "type": row[1],
                    "nullable": row[2] == "t",
                    "default": row[3],
                    "comment": row[4],
                    "extra": row[5],
                }
                for row in columns
            ],
            "primary_key": primary_key,
            "indexes": [
                {key: value for key, value in index.items() if key != "primary"}
                for index in index_list
            ],
            "foreign_keys": [
                {
                    "name": row[0],
                    "columns": json.loads(str(row[1])),
                    "references": {
                        "schema": row[2],
                        "table": row[3],
                        "columns": json.loads(str(row[4])),
                    },
                }
                for row in foreign_keys
            ],
        }

    async def _metadata(self, target: Target, sql: str) -> list[list[Cell]]:
        [statement], _ = await self._read(target, sql, limit=100_000)
        return self._rows(statement)

    def _rows(self, statement: Statement) -> list[list[Cell]]:
        outcome = statement.outcome
        if isinstance(outcome, StatementError):
            raise AdminerMcpError(f"Metadata query failed: {outcome.message}")
        if isinstance(outcome, ResultSet):
            return outcome.rows
        return []

    async def query(
        self,
        sql: str,
        profile: str | None,
        database: str | None,
        schema: str | None,
        max_rows: int | None,
    ) -> dict[str, Any]:
        target = self._target(profile, database, schema)
        classification = classify(sql, target.dialect)
        check_query(classification, target.dialect)
        await self._check_backslashes(target, sql)
        limit = self._max_rows(target.profile, max_rows)
        statements, warnings = await self._read(target, sql, limit)
        return self._result(
            target, statements, len(classification.statements), limit, warnings, classification
        )

    async def explain(
        self,
        sql: str,
        analyze: bool,
        profile: str | None,
        database: str | None,
        schema: str | None,
    ) -> dict[str, Any]:
        target = self._target(profile, database, schema)
        if len(classify(sql, target.dialect).statements) != 1:
            raise PolicyError("explain takes exactly one statement.")
        flavor: Flavor | None = None
        if analyze and target.dialect.uses_server_info:
            flavor = (await self._server_info(target)).flavor
        explain_sql = target.dialect.sql_explain(sql.strip().rstrip(";"), analyze, flavor)
        check_query(classify(explain_sql, target.dialect), target.dialect)
        await self._check_backslashes(target, explain_sql)
        statements, warnings = await self._read(target, explain_sql, limit=10_000)
        return self._result(target, statements, 1, 10_000, warnings)

    async def execute(
        self,
        sql: str,
        allow_full_table: bool,
        atomic: bool,
        dry_run: bool,
        profile: str | None,
        database: str | None,
        schema: str | None,
        max_rows: int | None,
    ) -> dict[str, Any]:
        target = self._target(profile, database, schema)
        classification = classify(sql, target.dialect)
        plan = check_execute(
            classification,
            target.dialect,
            allow_write=target.profile.allow_write,
            allow_ddl=target.profile.allow_ddl,
            allow_full_table=allow_full_table,
            atomic=atomic,
            dry_run=dry_run,
            profile_name=target.profile.name,
        )
        await self._check_backslashes(target, sql)
        limit = self._max_rows(target.profile, max_rows)
        dialect = target.dialect
        wrapped = plan.mode in (ExecuteMode.ATOMIC, ExecuteMode.DRY_RUN)
        if wrapped and dialect.transactional_engines:
            plan.warnings.extend(await self._check_engines(target, classification))
        if wrapped:
            end = dialect.commit_sql if plan.mode == ExecuteMode.ATOMIC else dialect.rollback_sql
            # The newline and ';' end the agent SQL even if it ends with a line comment.
            full_sql = f"{dialect.begin_sql}\n{sql}\n;\n{end}"
        else:
            full_sql = sql
        page, warnings = await self._run(target, full_sql, limit)
        statements = page.statements
        count = len(classification.statements)
        incomplete_rollback = False
        if wrapped:
            if not statements or isinstance(statements[0].outcome, StatementError):
                raise AdminerMcpError("The MCP server could not start the transaction.")
            end_statement = statements[1 + count] if len(statements) > 1 + count else None
            incomplete_rollback = (
                plan.mode == ExecuteMode.DRY_RUN
                and end_statement is not None
                and _NOT_ROLLED_BACK in (end_statement.warnings or "")
            )
            statements = statements[1 : 1 + count]
            for statement in statements:
                statement.index -= 1
        result = self._result(
            target, statements, count, limit, warnings + plan.warnings, classification
        )
        if (
            wrapped
            and dialect.transactional_engines
            and any(isinstance(s.outcome, StatementError) for s in statements)
        ):
            result["warnings"].append(
                "A statement failed, so Adminer rolled the transaction back itself and its"
                " rollback warnings are not shown: a change that a trigger or a function made"
                " to a non-transactional table cannot be detected (ADR-0016)."
            )
        result["transaction"] = self._transaction(
            target.dialect, plan.mode, page, statements, classification, result["warnings"]
        )
        if incomplete_rollback:
            result["transaction"]["outcome"] = "rollback_incomplete"
            result["warnings"] = [
                w for w in result["warnings"] if not w.startswith("Dry run: the statements ran")
            ]
            result["warnings"].append(
                "The rollback was incomplete: a non-transactional table (for example MyISAM,"
                " changed through a trigger or a function) kept its changes. Check the data"
                " (ADR-0016)."
            )
        return result

    async def _check_engines(self, target: Target, classification: Classification) -> list[str]:
        """ADR-0016: atomic and dry_run only for tables whose engine rolls back."""
        tables: list[tuple[str | None, str]] = []
        for statement in classification.statements:
            for table in statement.targets:
                if table not in tables:
                    tables.append(table)
        if not tables:
            return []
        dialect = target.dialect
        plain = Target(target.profile, dialect, target.database, None)
        [engines], _ = await self._read(
            plain, dialect.sql_engines(target.database, tables), limit=10_000
        )
        rows = self._rows(engines)
        found = {(str(r[0]).lower(), str(r[1]).lower()): r for r in rows}
        by_name: dict[str, list[list[Cell]]] = {}
        for r in rows:
            by_name.setdefault(str(r[1]).lower(), []).append(r)
        problems: list[str] = []
        with_triggers: list[str] = []
        for database, name in tables:
            db = database or target.database
            row: list[Cell] | None
            if db is not None:
                row = found.get((db.lower(), name.lower()))
            else:
                candidates = by_name.get(name.lower(), [])
                row = candidates[0] if len(candidates) == 1 else None
            label = f"{db}.{name}" if db else name
            if row is None:
                problems.append(f"{label} was not found, so its engine cannot be checked")
                continue
            engine, table_type, triggers = row[2], row[3], row[4]
            if table_type == "VIEW":
                problems.append(f"{label} is a view; the engines of its tables are not checked")
            elif not isinstance(engine, str) or engine.lower() not in dialect.transactional_engines:
                problems.append(f"{label} uses the {engine} engine, which does not roll back")
            if isinstance(triggers, str) and triggers != "0":
                with_triggers.append(label)
        if problems:
            raise PolicyError(
                "atomic and dry_run need tables whose changes a rollback undoes: "
                + "; ".join(problems)
                + ". Run execute without atomic and dry_run if the change is intended (ADR-0016)."
            )
        if with_triggers:
            return [
                f"Triggers on {', '.join(with_triggers)} can change other tables; their engines"
                " were not checked and a rollback may not undo those changes (ADR-0016)."
            ]
        return []

    def _transaction(
        self,
        dialect: Dialect,
        mode: ExecuteMode,
        page: SqlPage,
        statements: list[Statement],
        classification: Classification,
        warnings: list[str],
    ) -> dict[str, Any]:
        failed = next((s.index for s in statements if isinstance(s.outcome, StatementError)), None)
        rolled_back = page.adminer_rolled_back
        inferred = False
        if (
            not rolled_back
            and not dialect.adminer_reports_rollback
            and mode in (ExecuteMode.NONE, ExecuteMode.EXPLICIT)
            and transaction_open_at_end(classification.statements, dialect, failed)
        ):
            rolled_back = inferred = True
        outcome = "none"
        if mode == ExecuteMode.DRY_RUN:
            outcome = "rolled_back" if failed else "dry_run_rolled_back"
            if failed is None:
                warnings.append(
                    "Dry run: the statements ran and were rolled back; nothing was saved."
                )
        elif mode == ExecuteMode.ATOMIC:
            outcome = "rolled_back" if failed or page.adminer_rolled_back else "committed"
            if outcome == "rolled_back":
                warnings.append("The atomic block was rolled back; nothing was saved.")
        elif mode == ExecuteMode.EXPLICIT:
            ran = {s.index for s in statements if not isinstance(s.outcome, StatementError)}
            for statement in classification.statements:
                if statement.index in ran and statement.keyword in ("COMMIT", "END"):
                    outcome = "committed"
                elif statement.index in ran and statement.keyword in ("ROLLBACK", "ABORT"):
                    outcome = "rolled_back"
        if rolled_back and mode in (ExecuteMode.NONE, ExecuteMode.EXPLICIT):
            outcome = "rolled_back_by_adminer"
            warnings.append(
                "Adminer rolled back an unfinished transaction at the end of the request;"
                " no change from the transaction was saved (ADR-0012)."
                + (
                    " Adminer does not report this for this driver; the MCP server inferred it"
                    " from the statements (ADR-0017)."
                    if inferred
                    else ""
                )
            )
        if (
            failed is not None
            and failed > 1
            and mode in (ExecuteMode.NONE, ExecuteMode.EXPLICIT)
            and outcome != "rolled_back_by_adminer"
        ):
            warnings.append(
                f"Statements before statement {failed} ran in autocommit and stay applied."
            )
        return {"mode": mode.value, "outcome": outcome, "failed_statement": failed}

    async def reconnect(self, profile: str | None) -> dict[str, Any]:
        resolved = self.config.get(profile)
        client = self._client(resolved)
        await client.reconnect()
        return {
            "profile": resolved.name,
            "state": client.state.value,
            "adminer_version": client.version,
            "warnings": [client.version_warning] if client.version_warning else [],
        }

    async def shutdown(self) -> None:
        """Log out every active session (ADR-0011), then close the HTTP clients."""
        clients = list(self._clients.values())
        await asyncio.gather(*(client.logout() for client in clients), return_exceptions=True)
        await asyncio.gather(*(client.aclose() for client in clients), return_exceptions=True)
        self._clients.clear()

    # -- output ---------------------------------------------------------------

    def _result(
        self,
        target: Target,
        statements: list[Statement],
        expected: int,
        limit: int,
        warnings: list[str],
        classification: Classification | None = None,
    ) -> dict[str, Any]:
        warnings = list(warnings)
        keywords = {s.index: s.keyword for s in classification.statements} if classification else {}
        for statement in statements:
            if statement.dropped_results and keywords.get(statement.index, "CALL") != "CALL":
                # Several results for a statement that is not CALL: the server ran SQL that the
                # classifier did not see as a separate statement.
                warnings.append(
                    f"Statement {statement.index} returned several results although it is not"
                    " a CALL: the server may have run statements that the MCP server did not"
                    " check. Check the SQL and report this as a bug."
                )
                logger.warning("statement %s returned several results", statement.index)
        budget = [MAX_OUTPUT_CHARS]
        output = [self._statement(target, s, limit, budget, warnings) for s in statements]
        failed = next((s for s in statements if isinstance(s.outcome, StatementError)), None)
        if failed is not None and failed.index < expected:
            warnings.append(
                f"Statement {failed.index} failed; statements {failed.index + 1}-{expected}"
                " did not run."
            )
        elif failed is None and len(statements) != expected:
            warnings.append(
                f"The MCP server expected {expected} statements but Adminer ran"
                f" {len(statements)}. The statement split may differ; check the results."
            )
            logger.warning(
                "statement count mismatch: expected %s, got %s", expected, len(statements)
            )
        return {
            "profile": target.profile.name,
            "database": target.database,
            "schema": target.schema,
            "statements": output,
            "warnings": warnings,
        }

    def _statement(
        self,
        target: Target,
        statement: Statement,
        limit: int,
        budget: list[int],
        warnings: list[str],
    ) -> dict[str, Any]:
        item: dict[str, Any] = {"index": statement.index, "sql": statement.sql}
        outcome = statement.outcome
        if isinstance(outcome, ResultSet):
            rows, truncated_cells, cut = self._rows_output(outcome.rows, target.profile, budget)
            item.update(
                kind="result_set",
                columns=[
                    {"name": c.name, "type": c.type, "table": c.table} for c in outcome.columns
                ],
                rows=rows,
                returned_rows=len(rows),
                total_rows=outcome.total_rows,
                truncated=len(rows) < outcome.total_rows,
                truncated_cells=truncated_cells,
            )
            if outcome.total_rows > len(rows) and not cut:
                warnings.append(
                    f"Statement {statement.index}: the result had {outcome.total_rows} rows,"
                    f" {len(rows)} returned. max_rows limits only the output: the database and"
                    " Adminer still processed the whole result. Add LIMIT to the SQL (ADR-0010)."
                )
            if cut:
                warnings.append(
                    f"Statement {statement.index}: the output was cut after {len(rows)} rows"
                    f" because it exceeded {MAX_OUTPUT_CHARS} characters."
                )
        elif isinstance(outcome, Empty):
            item.update(kind="empty", columns=None, rows=[], returned_rows=0, total_rows=0)
        elif isinstance(outcome, Affected):
            item.update(kind="affected", affected_rows=outcome.affected_rows)
        elif isinstance(outcome, StatementError):
            item.update(kind="error", error=outcome.message)
        if statement.warnings:
            item["warnings"] = statement.warnings
        if statement.dropped_results:
            warnings.append(
                f"Statement {statement.index} returned {statement.dropped_results} more"
                " result(s) that are not shown (for example further result sets of CALL)."
            )
        return item

    def _rows_output(
        self, rows: list[list[Cell]], profile: Profile, budget: list[int]
    ) -> tuple[list[list[Any]], int, bool]:
        output: list[list[Any]] = []
        truncated_cells = 0
        for row in rows:
            converted = []
            for cell in row:
                value, cut = self._cell(cell, profile.max_cell_chars)
                truncated_cells += cut
                converted.append(value)
            size = sum(len(v) if isinstance(v, str) else 8 for v in converted) + 4 * len(converted)
            if size > budget[0]:
                return output, truncated_cells, True
            budget[0] -= size
            output.append(converted)
        return output, truncated_cells, False

    @staticmethod
    def _cell(cell: Cell, max_chars: int) -> tuple[Any, int]:
        if isinstance(cell, Binary):
            return {"binary_bytes": cell.size}, 0
        if isinstance(cell, str) and len(cell) > max_chars:
            return f"{cell[:max_chars]}… [truncated, {len(cell)} characters]", 1
        return cell, 0
