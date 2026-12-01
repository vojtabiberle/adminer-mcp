"""Statement categories of the SQL classifier (docs/sql-safety.md).

A separate module, so that dialects can map keywords to categories without importing
`safety` (which imports the dialects).
"""

from __future__ import annotations

from enum import StrEnum


class Category(StrEnum):
    READ = "read"
    SESSION = "session"
    SESSION_PRIVILEGED = "session_privileged"
    LOCK = "lock"
    TRANSACTION = "transaction"
    DML = "dml"
    DDL = "ddl"
    UNKNOWN = "unknown"


SEVERITY = {
    Category.READ: 0,
    Category.SESSION: 1,
    Category.SESSION_PRIVILEGED: 2,
    Category.LOCK: 3,
    Category.TRANSACTION: 4,
    Category.DML: 5,
    Category.DDL: 6,
    Category.UNKNOWN: 7,
}
"""Order for "the strictest category wins" (e.g. a MySQL SET with several assignments)."""


def strictest(categories: list[Category]) -> Category:
    return max(categories, key=SEVERITY.__getitem__)
