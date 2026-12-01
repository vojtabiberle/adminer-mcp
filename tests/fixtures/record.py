"""Record Adminer HTML responses from the Docker test environment as parser fixtures.

Usage:
    docker compose -f docker/compose.yml up -d --build --wait
    uv run python tests/fixtures/record.py                       # all backends, pinned version
    uv run python tests/fixtures/record.py --backend mysql --version 6.4.0

Fixtures go to tests/fixtures/adminer-<version>/<backend>/ (RFC-0003). The script talks to
Adminer with plain httpx on purpose, so the fixtures do not depend on the client code that
the tests check. Never record fixtures from a real server: they would contain real data.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

PINNED_VERSION = "6.3.1"
FIXTURES_DIR = Path(__file__).parent
NATIVE_URL = os.environ.get("IT_ADMINER_URL", "http://127.0.0.1:8088/adminer.php")
PDO_URL = os.environ.get("IT_ADMINER_PDO_URL", "http://127.0.0.1:8089/adminer.php")

TOKEN_RE = re.compile(r"name=['\"]token['\"] value=['\"]([^'\"]+)")


@dataclass(frozen=True)
class Backend:
    name: str
    driver: str
    server: str
    url: str
    users: dict[str, str]
    reader: str = "reader"
    writer: str = "writer"
    admin: str = "root"
    recordings: list[tuple[str, Callable[[Recorder], str]]] = field(default_factory=list)


def token_of(html: str) -> str:
    match = TOKEN_RE.search(html)
    if match is None:
        raise RuntimeError("no token in the page")
    return match.group(1)


def new_client() -> httpx.Client:
    return httpx.Client(cookies={"adminer_lang": "en"}, follow_redirects=False, timeout=30)


class Recorder:
    def __init__(self, backend: Backend) -> None:
        self.backend = backend

    def login(
        self, client: httpx.Client, user: str, password: str, db: str = "app"
    ) -> httpx.Response:
        url = self.backend.url
        page = client.get(url)
        response = client.post(
            url,
            data={
                "auth[driver]": self.backend.driver,
                "auth[server]": self.backend.server,
                "auth[username]": user,
                "auth[password]": password,
                "auth[db]": db,
                "token": token_of(page.text),
            },
        )
        location = response.headers["location"]
        return client.get(httpx.URL(url).join(location), follow_redirects=True)

    def base_params(self, user: str) -> dict[str, str]:
        return {self.backend.driver: self.backend.server, "username": user}

    def sql_params(self, user: str, db: str | None = "app", ns: str | None = "") -> dict[str, str]:
        params = self.base_params(user)
        if db is not None:
            params["db"] = db
            if ns is not None and self.backend.driver == "pgsql":
                params["ns"] = ns
        params["sql"] = ""
        return params

    def run_sql(
        self,
        user: str,
        query: str,
        limit: int = 20,
        db: str | None = "app",
        ns: str | None = "",
    ) -> str:
        with new_client() as client:
            page = self.login(client, user, self.backend.users[user], db or "")
            response = client.post(
                self.backend.url,
                params=self.sql_params(user, db, ns),
                data={
                    "query": query,
                    "limit": str(limit),
                    "error_stops": "1",
                    "token": token_of(page.text),
                },
            )
            if response.is_redirect:
                raise RuntimeError(f"SQL request redirected to {response.headers['location']}")
            return response.text

    # -- recordings shared by all backends -----------------------------------------------

    def login_page(self) -> str:
        with new_client() as client:
            return client.get(self.backend.url).text

    def login_failed(self) -> str:
        with new_client() as client:
            return self.login(client, self.backend.reader, "wrong-password").text

    def logged_in(self) -> str:
        with new_client() as client:
            reader = self.backend.reader
            return self.login(client, reader, self.backend.users[reader]).text

    def csrf_invalid(self) -> str:
        reader = self.backend.reader
        with new_client() as client:
            self.login(client, reader, self.backend.users[reader])
            response = client.post(
                self.backend.url,
                params=self.sql_params(reader),
                data={"query": "SELECT 1", "limit": "1", "token": "bad:token"},
            )
            return response.text

    def session_expired(self) -> str:
        with new_client() as client:
            client.get(self.backend.url)  # a session cookie without a login
            response = client.post(
                self.backend.url,
                params=self.sql_params(self.backend.reader),
                data={"query": "SELECT 1", "limit": "1", "token": "x:y"},
            )
            return response.text

    def logout(self) -> str:
        reader = self.backend.reader
        with new_client() as client:
            page = self.login(client, reader, self.backend.users[reader])
            response = client.post(
                self.backend.url,
                params=self.base_params(reader),
                data={"logout": "1", "token": token_of(page.text)},
            )
            location = response.headers["location"]
            return client.get(httpx.URL(self.backend.url).join(location)).text


def common(
    sql: dict[str, Callable[[Recorder], str]],
) -> list[tuple[str, Callable[[Recorder], str]]]:
    pages: dict[str, Callable[[Recorder], str]] = {
        "login_page": Recorder.login_page,
        "login_failed": Recorder.login_failed,
        "logged_in": Recorder.logged_in,
        **sql,
        "csrf_invalid": Recorder.csrf_invalid,
        "session_expired": Recorder.session_expired,
        "logout": Recorder.logout,
    }
    return list(pages.items())


PGSQL_SQL: dict[str, Callable[[Recorder], str]] = {
    "sql_mixed": lambda r: r.run_sql(
        "reader",
        "SELECT id, note, amount, data, payload, code, tags FROM orders ORDER BY id;"
        " SELECT 1 AS x WHERE false; BEGIN; SELECT archive_orders(); SELECT * FROM nope;",
        limit=2,
    ),
    "sql_values": lambda r: r.run_sql(
        "reader",
        "SELECT o.id, o.note, o.created_at, o.data, o.payload, c.name, c.email,"
        " NULL AS nothing, '' AS empty, 1 + 1 AS expr"
        " FROM orders o LEFT JOIN customers c ON c.id = o.customer_id ORDER BY o.id",
    ),
    "sql_big": lambda r: r.run_sql("reader", "SELECT * FROM big ORDER BY id", limit=5),
    "sql_affected": lambda r: r.run_sql(
        "writer",
        "BEGIN; INSERT INTO audit.log (message) VALUES ('a'), ('b') RETURNING id, message;"
        " UPDATE orders SET status = status WHERE id IN (1, 2);"
        " DELETE FROM audit.log WHERE false; ROLLBACK;",
    ),
    "sql_adminer_rollback": lambda r: r.run_sql(
        "writer", "BEGIN; UPDATE orders SET status = 'x' WHERE id = 1;"
    ),
    "sql_read_only_violation": lambda r: r.run_sql(
        "writer", "SET default_transaction_read_only = on; SELECT archive_orders();"
    ),
    "sql_syntax_error": lambda r: r.run_sql("reader", "SELEC 1"),
    "sql_comment_only": lambda r: r.run_sql("reader", "SELECT 1 AS one;\n-- just a comment\n"),
    "sql_notice": lambda r: r.run_sql(
        "postgres", "DO $$ BEGIN RAISE NOTICE 'hello from notice'; END $$; SELECT 2 AS two"
    ),
    "sql_schema": lambda r: r.run_sql("reader", "SELECT message FROM log", ns="audit"),
    "sql_bad_schema": lambda r: r.run_sql("reader", "SELECT 1", ns="no_such_schema"),
    "sql_no_db": lambda r: r.run_sql("reader", "SELECT current_database()", db=None),
}

MYSQL_SQL: dict[str, Callable[[Recorder], str]] = {
    "sql_mixed": lambda r: r.run_sql(
        "reader",
        "SELECT id, note, amount, data, payload, code, tags FROM orders ORDER BY id;"
        " SELECT 1 AS x FROM DUAL WHERE false; BEGIN; SELECT archive_orders(); SELECT * FROM nope;",
        limit=2,
    ),
    "sql_values": lambda r: r.run_sql(
        "reader",
        "SELECT o.id, o.note, o.created_at, o.data, o.payload, c.name, c.email,"
        " NULL AS nothing, '' AS `empty`, 1 + 1 AS expr"
        " FROM orders o LEFT JOIN customers c ON c.id = o.customer_id ORDER BY o.id",
    ),
    "sql_big": lambda r: r.run_sql("reader", "SELECT * FROM big ORDER BY id", limit=5),
    "sql_affected": lambda r: r.run_sql(
        "writer",
        "BEGIN; INSERT INTO log (message) VALUES ('a'), ('b');"
        " UPDATE orders SET status = 'paid' WHERE id IN (1, 2);"
        " DELETE FROM log WHERE false; ROLLBACK;",
    ),
    "sql_adminer_rollback": lambda r: r.run_sql(
        "writer", "BEGIN; UPDATE orders SET status = 'x' WHERE id = 1;"
    ),
    "sql_read_only_violation": lambda r: r.run_sql(
        "writer", "SET SESSION TRANSACTION READ ONLY; SELECT archive_orders();"
    ),
    "sql_syntax_error": lambda r: r.run_sql("reader", "SELEC 1"),
    "sql_comment_only": lambda r: r.run_sql("reader", "SELECT 1 AS one;\n-- just a comment\n"),
    "sql_warning": lambda r: r.run_sql(
        "reader", "SELECT CAST('abc' AS SIGNED) AS n; SELECT 2 AS two"
    ),
    "sql_rollback_warning": lambda r: r.run_sql(
        "writer", "BEGIN; INSERT INTO mylog (message) VALUES ('recorded'); ROLLBACK;"
    ),
    "sql_executable_comment": lambda r: r.run_sql(
        "reader", "SELECT 1 AS one; /*!40001 SELECT 2 AS two */"
    ),
    "sql_call": lambda r: r.run_sql("reader", "CALL two_results()"),
    "sql_no_db": lambda r: r.run_sql("reader", "SELECT DATABASE()", db=None),
}

PG_USERS = {"reader": "reader-test-pw", "writer": "writer-test-pw", "postgres": "postgres-test-pw"}
MYSQL_USERS = {"reader": "reader-test-pw", "writer": "writer-test-pw", "root": "root-test-pw"}

BACKENDS = {
    backend.name: backend
    for backend in (
        Backend("pgsql", "pgsql", "postgres", NATIVE_URL, PG_USERS, admin="postgres",
                recordings=common(PGSQL_SQL)),
        Backend("pgsql-pdo", "pgsql", "postgres", PDO_URL, PG_USERS, admin="postgres",
                recordings=common(PGSQL_SQL)),
        Backend("mysql", "server", "mysql", NATIVE_URL, MYSQL_USERS, recordings=common(MYSQL_SQL)),
        Backend("mysql-pdo", "server", "mysql", PDO_URL, MYSQL_USERS,
                recordings=common(MYSQL_SQL)),
        Backend("mariadb", "server", "mariadb", NATIVE_URL, MYSQL_USERS,
                recordings=common(MYSQL_SQL)),
        Backend("mariadb-pdo", "server", "mariadb", PDO_URL, MYSQL_USERS,
                recordings=common(MYSQL_SQL)),
    )
}  # fmt: skip


def record(backend: Backend, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    recorder = Recorder(backend)
    for name, function in backend.recordings:
        html = function(recorder)
        (out / f"{name}.html").write_text(html, encoding="utf-8")
        print(f"recorded {backend.name}/{name}.html ({len(html)} bytes)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record Adminer HTML responses as fixtures.")
    parser.add_argument("--version", default=PINNED_VERSION, help="Adminer version (directory)")
    parser.add_argument(
        "--backend", action="append", choices=sorted(BACKENDS), help="default: all backends"
    )
    parser.add_argument("--out", type=Path, help="default: tests/fixtures/adminer-<version>")
    args = parser.parse_args(argv)
    out = args.out or FIXTURES_DIR / f"adminer-{args.version}"
    for name in args.backend or list(BACKENDS):
        record(BACKENDS[name], out / name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
