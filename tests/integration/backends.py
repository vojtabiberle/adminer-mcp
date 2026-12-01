"""Backends of the integration tests: what differs between the servers (RFC-0003).

Values that differ by server or by Adminer extension live here, not in `if` branches of
the tests. The seeds (docker/postgres/init.sql, docker/mysql/init.sql) define the data.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

NATIVE_URL = os.environ.get("IT_ADMINER_URL", "http://127.0.0.1:8088/adminer.php")
PDO_URL = os.environ.get("IT_ADMINER_PDO_URL", "http://127.0.0.1:8089/adminer.php")
ADMINER = os.environ.get("IT_ADMINER", "native")
ADMINER_URL = PDO_URL if ADMINER == "pdo" else NATIVE_URL
EXPECTED_ADMINER_VERSION = os.environ.get("ADMINER_EXPECTED_VERSION", "6.3.1")
EXPECTED_SERVER_VERSION = os.environ.get("IT_EXPECTED_SERVER_VERSION", "")
"""Prefix of the server version (e.g. "8.0" or "17"), checked when set."""


@dataclass(frozen=True)
class Backend:
    name: str
    driver: str
    server: str
    admin_user: str
    admin_password: str
    databases: list[str]
    """list_databases of the reader."""
    log_table: str
    """The InnoDB / plain log table, with the schema where there is one."""
    prefixed_table: tuple[str, str]
    """(schema.table or database.table, expected schema field)."""
    current_database_sql: str
    no_database_value: str | None
    """The current database without a database in the profile."""
    missing_table_error: str
    read_only_error: str
    wrong_password_error: str
    amount_type: str
    status_default: str
    indexes: set[str]
    references_schema: str
    exact_estimates: bool
    """Estimated rows equal the real count after ANALYZE (PostgreSQL)."""

    @property
    def pdo(self) -> bool:
        return ADMINER == "pdo"

    @property
    def is_mysql(self) -> bool:
        return self.driver == "server"

    def url_params(self, user: str) -> dict[str, str]:
        params = {self.driver: self.server, "username": user, "db": "app", "sql": ""}
        if self.driver == "pgsql":
            params["ns"] = ""
        return params


def _mysql(name: str, status_default: str) -> Backend:
    return Backend(
        name=name,
        driver="server",
        server=name,
        admin_user="root",
        admin_password="root-test-pw",
        databases=["app", "other"],
        log_table="log",
        prefixed_table=("app.log", "app"),
        current_database_sql="SELECT DATABASE()",
        no_database_value=None,
        missing_table_error="Table 'app.nope' doesn't exist",
        read_only_error="READ ONLY transaction",
        wrong_password_error="Access denied for user 'reader'",
        amount_type="decimal(30,10)",
        status_default=status_default,
        indexes={"PRIMARY", "orders_status_idx", "orders_customer_status_idx"},
        references_schema="app",
        exact_estimates=False,
    )


BACKENDS = {
    "pgsql": Backend(
        name="pgsql",
        driver="pgsql",
        server="postgres",
        admin_user="postgres",
        admin_password="postgres-test-pw",
        databases=["app", "other", "postgres"],
        log_table="audit.log",
        prefixed_table=("audit.log", "audit"),
        current_database_sql="SELECT current_database()",
        no_database_value="postgres",
        missing_table_error='relation "nope" does not exist',
        read_only_error="read-only transaction",
        wrong_password_error="password authentication failed",
        amount_type="numeric(30,10)",
        status_default="'new'::text",
        indexes={"orders_pkey", "orders_status_idx"},
        references_schema="public",
        exact_estimates=True,
    ),
    # MySQL reports a literal default without quotes, MariaDB as an SQL expression.
    "mysql": _mysql("mysql", "new"),
    "mariadb": _mysql("mariadb", "'new'"),
}


def selected_backends() -> list[Backend]:
    names = [n.strip() for n in os.environ.get("IT_BACKENDS", ",".join(BACKENDS)).split(",")]
    unknown = [name for name in names if name and name not in BACKENDS]
    if unknown:
        raise ValueError(f"Unknown IT_BACKENDS entries: {unknown}; known: {list(BACKENDS)}")
    return [BACKENDS[name] for name in names if name]


def profiles_toml(backend: Backend) -> str:
    """Profiles for one backend. Passwords come from IT_* variables set by the fixture."""
    common = f'url = "{ADMINER_URL}"\ndriver = "{backend.driver}"\nserver = "{backend.server}"'
    return f"""
default_profile = "reader"

[profiles.reader]
{common}
username = "reader"
password = {{ env = "IT_READER_PW" }}
database = "app"

[profiles.writer]
{common}
username = "writer"
password = {{ env = "IT_WRITER_PW" }}
database = "app"
allow_write = true

[profiles.admin]
{common}
username = "{backend.admin_user}"
password = {{ env = "IT_ADMIN_PW" }}
database = "app"
allow_write = true
allow_ddl = true

[profiles.nodb]
{common}
username = "reader"
password = {{ env = "IT_READER_PW" }}

[profiles.wrong]
{common}
username = "reader"
password = {{ env = "IT_WRONG_PW" }}
"""
