# ADR-0015: One dialect for MySQL and MariaDB, flavor detected at runtime

- **Status:** Accepted
- **Date:** 2026-12-01
- **Related:** PRD-0002, RFC-0002, ADR-0009

## Context

Adminer has one driver id, `server`, for MySQL and MariaDB. The URL, the login and the HTML are the same for both. The servers differ in a few places that matter to the MCP server:

- `EXPLAIN ANALYZE` exists only in MySQL 8.0.18+. MariaDB has `ANALYZE <statement>` instead (RFC-0002, E1).
- `information_schema` reports column types and defaults in different forms.
- The server `sql_mode` can contain `NO_BACKSLASH_ESCAPES`. Adminer then splits SQL differently from sqlglot (RFC-0002, F8).

Adminer knows the flavor, but prints it only as text in the breadcrumb.

## Decision

- One dialect, `MySqlDialect`, for the driver `server`. The configuration keeps the aliases `mysql` and `mariadb` → `server`. There is no flavor field in the profile.
- The flavor and `sql_mode` come from `dialect.sql_server_info()` (`SELECT DATABASE(), CURRENT_USER(), VERSION(), @@SESSION.sql_mode`). The result is cached per login session and dropped on a new login.
- The server info is fetched lazily, only when a decision needs it: `explain(analyze=true)`, and SQL that contains a backslash. Other calls make no extra request.
- `adminer-mcp check` uses the same SQL for every dialect, so `cli.py` contains no driver-specific SQL.

## Alternatives considered

- **Separate dialects `mysql` and `mariadb`, chosen in the profile** – the user can get it wrong (MariaDB behind a host called `mysql`), and Adminer does not use the distinction. A wrong choice would give the wrong EXPLAIN syntax or wrong split assumptions.
- **Read the flavor from the Adminer HTML** – one more markup dependency for something one SQL query answers reliably.
- **Fetch the server info right after every login** – simpler, but it costs one request per session for every MySQL profile, also for profiles that never need it.
- **Try `EXPLAIN ANALYZE` and fall back to `ANALYZE` on a syntax error** – two requests, and the error result would have to be hidden from the agent.

## Consequences

- The first `explain(analyze=true)` and the first SQL with a backslash in a session take one extra request.
- A server that changes its global `sql_mode` during a session is not noticed until the next login. A `SET sql_mode` in the agent SQL is `unknown` in the classifier (RFC-0002), so the agent cannot change it in a way that the MCP server does not see.
