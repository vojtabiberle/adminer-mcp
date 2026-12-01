# ADR-0018: Metadata output for drivers without schemas

- **Status:** Accepted
- **Date:** 2026-12-01
- **Related:** PRD-0002, RFC-0002, ADR-0008, ADR-0009

## Context

The metadata tools were designed for PostgreSQL: a database contains schemas, `list_tables` without `schema` lists all non-system schemas, the output has a `schema` field, and `describe_table` accepts `schema.table`. In MySQL, a database *is* the schema (`information_schema.tables.table_schema` holds the database name). The Adminer URL has no `ns`. A connection without a database has `DATABASE() = NULL`, and unqualified names do not resolve.

MySQL metadata also contains information that PostgreSQL shows in other places: `auto_increment` and `ON UPDATE CURRENT_TIMESTAMP` are in `EXTRA`, not in the default, and the storage engine decides whether a table is transactional (ADR-0016).

## Decision

For drivers with `supports_schemas = False`:

- The `schema` parameter and `list_schemas` return "driver has no schemas" (already implemented).
- The `schema` fields in the output (`list_tables`, `describe_table`, `foreign_keys[].references.schema`) contain the **database name**. Foreign keys can point to another database, so the field is needed.
- `list_tables` needs a database (parameter or profile). Without one, it returns `PolicyError` with the hint to pass `database`, instead of an empty list.
- In `describe_table`, `db.table` means database and table. The prefix overrides the `database` parameter for this one lookup.
- `list_databases` hides `information_schema`, `performance_schema`, `mysql` and `sys`. The agent can still query them by name.

For all drivers (additive changes to the tool contract):

- `describe_table.columns[]` gets `extra`: MySQL `EXTRA` (`auto_increment`, `on update CURRENT_TIMESTAMP`, `VIRTUAL GENERATED`, …), `null` for PostgreSQL.
- `describe_table` and `list_tables` get `engine`: the MySQL storage engine, `null` for views and for PostgreSQL.
- `indexes[].definition` is driver-specific text: `CREATE INDEX …` for PostgreSQL, the index type (`BTREE`, `FULLTEXT`, `SPATIAL`, `HASH`) for MySQL. Prefix indexes are shown in `columns` as `name(5)`, and functional indexes as `(expression)`.
- `columns[].default` is the text the server reports. MySQL returns literals without quotes, MariaDB returns SQL expressions (`'new'`). No default is `null` on both.

## Alternatives considered

- **`schema: null` in the MySQL output** – loses the database of a cross-database foreign key, and differs from what `information_schema` says.
- **`list_tables` without a database lists the tables of all databases** – can be very large on shared servers, and it is not what a PostgreSQL call without `schema` means (one database, all schemas).
- **Build a `CREATE INDEX` definition for MySQL** – fragile (prefixes, expressions, descending columns, parser options). The agent can run `SHOW CREATE TABLE` when it needs the exact DDL.
- **Put `auto_increment` into `default`** – mixes two meanings in one field.

## Consequences

- The same field names hold slightly different things per driver. tools.md documents the differences per driver.
- PostgreSQL outputs get two new keys with `null` values. Clients that check for exact keys must accept them.
