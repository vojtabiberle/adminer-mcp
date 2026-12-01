# ADR-0017: Infer Adminer's final rollback for drivers without a marker

- **Status:** Accepted
- **Date:** 2026-12-01
- **Related:** PRD-0002, RFC-0002, ADR-0012

## Context

ADR-0012 reports the outcome `rolled_back_by_adminer` when the response contains `ROLLBACK -- Adminer`. Adminer prints this marker only if `connection()->inTransaction()` returns true. The MySQLi driver of Adminer 6.3.1 always returns `false` ("MySQLi exposes no API for it"). Adminer still rolls back at the end of every request, but silently. `BEGIN; INSERT …` without `COMMIT` on MySQL would be reported today as `mode: explicit, outcome: none`. That is wrong, because nothing was saved.

MySQL has no session variable that shows an open transaction (MariaDB has `@@in_transaction`, MySQL does not).

## Decision

- A new dialect member, `adminer_reports_rollback` (`True` for PostgreSQL, `False` for MySQL).
- If it is `False`, the service infers the transaction state from the classified statements that ran (all of them, or up to and including the failed one):
  - `BEGIN` and `START TRANSACTION` open a transaction;
  - `COMMIT` and `ROLLBACK` close it;
  - in dialects without transactional DDL, `ddl` and `unknown` statements and implicit-commit `transaction` statements (`LOCK TABLES`, `UNLOCK TABLES`, `SET autocommit`) close it with a commit (RFC-0002, T3).
- If a transaction is open at the end, the outcome is `rolled_back_by_adminer`. The warning says that the outcome was inferred.
- If a statement failed inside an open transaction, the warning does not say "statements before statement N … stay applied" for the statements of that transaction. It says that they were rolled back.
- The marker from ADR-0012 still wins when it is present (PostgreSQL, and MySQL if a later Adminer version prints it).

## Alternatives considered

- **Add a probe statement at the end of the request** – MySQL has no variable for it. `@@in_transaction` would work only on MariaDB.
- **Reject `BEGIN` without `COMMIT` on MySQL** – the classifier already warns before the run. Rejecting it would break the explicit mode, which works within one request.
- **Leave the outcome `none`** – it reports a change as saved when it was not.

## Consequences

- The outcome on MySQL is an inference. It can be wrong in rare cases that the classifier does not model, for example a stored procedure that runs `COMMIT`. The warning text says that the outcome was inferred.
- The tests for ADR-0012 run on both drivers, so a future Adminer change that adds the marker for MySQL is noticed (the marker takes precedence, and the canary from ADR-0019 shows the change).
