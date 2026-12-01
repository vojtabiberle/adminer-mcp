"""SQL classification and policy checks.

See docs/sql-safety.md, ADR-0006, ADR-0007, ADR-0013 and ADR-0014.

The classifier is a guard against agent mistakes, not a security boundary. It splits SQL into
statements with the sqlglot tokenizer, takes the category from the leading keyword, and uses
the sqlglot AST only for details (WHERE, data-modifying CTEs, SELECT INTO, FOR UPDATE,
function calls). sqlglot misparses some statements (e.g. START TRANSACTION as an alias), so a
statement whose leading keyword is not known is `unknown`, the most restricted category.
"""

from __future__ import annotations

import fnmatch
import logging
import re
from dataclasses import dataclass, field
from enum import StrEnum

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.simplify import simplify
from sqlglot.tokenizer_core import Token, TokenType

from adminer_mcp.categories import Category as Category  # re-exported
from adminer_mcp.categories import strictest
from adminer_mcp.dialects.base import Dialect
from adminer_mcp.errors import PolicyError

# sqlglot logs a warning for every statement it parses as a generic Command.
logging.getLogger("sqlglot").setLevel(logging.ERROR)


READ_CATEGORIES = frozenset({Category.READ, Category.SESSION})
DDL_CATEGORIES = frozenset({Category.DDL, Category.UNKNOWN})

_READ_KEYWORDS = {"SELECT", "WITH", "VALUES", "TABLE"}
_PLAIN_READ_KEYWORDS = {"SHOW"}  # reads that sqlglot does not parse
_DML_KEYWORDS = {"INSERT", "UPDATE", "DELETE", "MERGE"}
_TRANSACTION_KEYWORDS = {
    "BEGIN",
    "START",
    "COMMIT",
    "END",
    "ROLLBACK",
    "ABORT",
    "SAVEPOINT",
    "RELEASE",
}
_TRANSACTION_START = {"BEGIN", "START"}
_TRANSACTION_END = {"COMMIT", "END", "ROLLBACK", "ABORT"}
_DDL_KEYWORDS = {
    "CREATE", "ALTER", "DROP", "TRUNCATE", "COMMENT", "GRANT", "REVOKE", "REINDEX", "CLUSTER",
    "VACUUM", "ANALYZE", "ANALYSE", "REFRESH", "CALL", "DO", "SECURITY", "IMPORT", "REASSIGN",
}  # fmt: skip
# MariaDB: ANALYZE followed by one of these runs the statement; otherwise it is ANALYZE TABLE.
_ANALYZE_TABLE_WORDS = {"TABLE", "TABLES", "NO_WRITE_TO_BINLOG", "LOCAL"}
_FILE_WORDS = {"OUTFILE", "DUMPFILE"}
_IDENTIFIER_TOKENS = {TokenType.VAR, TokenType.IDENTIFIER}

# MySQL SET (RFC-0002): scopes and special first words of an assignment.
_MYSQL_SCOPES = {"GLOBAL", "SESSION", "LOCAL", "PERSIST", "PERSIST_ONLY"}
_MYSQL_SERVER_SCOPES = {"GLOBAL", "PERSIST", "PERSIST_ONLY"}
_MYSQL_SET_WORDS = {
    "NAMES": Category.SESSION,
    "CHARACTER": Category.SESSION,
    "CHARSET": Category.SESSION,
    "TRANSACTION": Category.SESSION_PRIVILEGED,
    "ROLE": Category.SESSION_PRIVILEGED,
    "PASSWORD": Category.UNKNOWN,
    "DEFAULT": Category.UNKNOWN,
    "RESOURCE": Category.UNKNOWN,
    "STATEMENT": Category.UNKNOWN,
}
# Character sets in which a backslash cannot be the second byte of a character. Others (gbk,
# big5, sjis, cp932, gb18030) would let a backslash stop escaping a quote (RFC-0002).
_SAFE_CHARSETS = {"utf8", "utf8mb3", "utf8mb4", "latin1", "ascii", "binary"}
_CHARSET_WORDS = {"NAMES", "CHARACTER", "CHARSET"}
_NUMBER_PREFIX = re.compile(r"^\s*[+-]?(?:\d+\.?\d*|\.\d+)")
_AUTOCOMMIT_OFF = re.compile(r"autocommit\s*:?=\s*['\"]?(?:0|off|false)\b", re.IGNORECASE)
_MYSQL_SET_VARIABLES = {
    "autocommit": (Category.TRANSACTION, "autocommit commits an open transaction"),
    "sql_mode": (Category.UNKNOWN, "sql_mode changes how the following SQL is parsed"),
}


@dataclass
class ClassifiedStatement:
    index: int
    """1-based, matches Adminer's `sql-N`."""
    sql: str
    category: Category
    keyword: str
    full_table: list[str] = field(default_factory=list)
    """Tables changed by UPDATE/DELETE/TRUNCATE without a restricting WHERE."""
    functions: set[str] = field(default_factory=set)
    note: str | None = None
    """Why the statement got its category, when it is not obvious."""
    rejected: bool = False
    """Both tools always reject the statement (`note` says why)."""
    targets: list[tuple[str | None, str]] = field(default_factory=list)
    """Tables that the statement writes, as (database or schema, table) (ADR-0016)."""


@dataclass
class Classification:
    statements: list[ClassifiedStatement]
    parse_error: str | None = None
    rejections: list[str] = field(default_factory=list)
    """Reasons to reject the whole SQL, from `dialect.rejected_patterns`."""

    def categories(self) -> set[Category]:
        return {statement.category for statement in self.statements}


def _split(sql: str, dialect: Dialect) -> list[tuple[str, list[Token]]]:
    """Split SQL into statements (text and tokens). Comments and empty statements disappear."""
    tokens = _tokenize(sql, dialect)
    statements: list[tuple[str, list[Token]]] = []
    current: list[Token] = []
    for token in [*tokens, None]:
        if token is None or token.token_type == TokenType.SEMICOLON:
            if current:
                statements.append((sql[current[0].start : current[-1].end + 1], current))
            current = []
        else:
            current.append(token)
    return statements


def _words(tokens: list[Token], count: int) -> list[str]:
    return [token.text.upper() for token in tokens[:count]]


def _function_names(tree: exp.Expr) -> set[str]:
    names: set[str] = set()
    for node in tree.find_all(exp.Func):
        if isinstance(node, exp.Anonymous):
            names.add(node.name.lower())
        else:
            names.add(node.sql_name().lower())
    return names


def _is_constant_true(condition: exp.Expr) -> bool:
    simplified = simplify(condition.copy())
    if isinstance(simplified, exp.Neg) and isinstance(simplified.this, exp.Literal):
        simplified = simplified.this  # -1 is as true as 1
    if isinstance(simplified, exp.Boolean):
        return bool(simplified.this)
    if isinstance(simplified, exp.Literal) and simplified.is_number:
        return float(simplified.this) != 0
    if isinstance(simplified, exp.Literal) and simplified.is_string:
        # MySQL converts '1abc' to 1; PostgreSQL reads 't', 'yes', 'on' as true.
        text = str(simplified.this)
        number = _NUMBER_PREFIX.match(text)
        if number:
            return float(number.group(0)) != 0
        return text.strip().lower() in ("t", "true", "y", "yes", "on")
    return False


def _unrestricted_tables(tree: exp.Expr) -> list[str]:
    tables = []
    for node in tree.find_all(exp.Update, exp.Delete):
        where = node.args.get("where")
        if where is None or _is_constant_true(where.this):
            target = node.this
            tables.append(target.sql() if target is not None else "?")
    return tables


def _write_targets(tree: exp.Expr) -> list[tuple[str | None, str]]:
    """Tables that INSERT/UPDATE/DELETE write. Multi-table forms count every table (safe side)."""
    tables: list[exp.Table] = []
    for node in tree.find_all(exp.Insert, exp.Update, exp.Delete):
        this = node.this
        if isinstance(node, exp.Delete) and node.args.get("tables"):
            by_alias = {table.alias_or_name.lower(): table for table in node.find_all(exp.Table)}
            for table in node.args["tables"]:
                tables.append(by_alias.get(table.name.lower(), table))
        elif isinstance(node, exp.Update) and this is not None:
            tables.extend(this.find_all(exp.Table))
        else:
            target = this.this if isinstance(this, exp.Schema) else this
            if isinstance(target, exp.Table):
                tables.append(target)
    found: list[tuple[str | None, str]] = []
    for table in tables:
        key = (table.db or None, table.name)
        if key not in found:
            found.append(key)
    return found


def _has_dml(tree: exp.Expr) -> bool:
    return any(True for _ in tree.find_all(exp.Insert, exp.Update, exp.Delete, exp.Merge))


def _parse(text: str, dialect: Dialect) -> exp.Expr | None:
    try:
        tree = sqlglot.parse_one(text, read=dialect.sqlglot_dialect)
    except SqlglotError:
        return None
    return None if isinstance(tree, exp.Command) else tree


def _classify_set(tokens: list[Token], keyword: str, dialect: Dialect) -> tuple[Category, str]:
    words = _words(tokens, 6)
    rest = [word for word in words[1:] if word not in ("SESSION", "LOCAL")]
    if keyword == "RESET":
        name = rest[0].lower() if rest else ""
        if name == "all" or name in dialect.guarded_settings:
            return Category.SESSION_PRIVILEGED, f"RESET {name}"
        return Category.SESSION, f"RESET {name}"
    if not rest:
        return Category.UNKNOWN, "empty SET"
    first = rest[0]
    if first in ("ROLE", "AUTHORIZATION", "CHARACTERISTICS", "TRANSACTION"):
        return Category.SESSION_PRIVILEGED, f"SET {first}"
    name = first.lower()
    if name in dialect.guarded_settings:
        return Category.SESSION_PRIVILEGED, f"SET {name}"
    return Category.SESSION, f"SET {name}"


def _split_assignments(tokens: list[Token]) -> list[list[Token]]:
    """Split the tokens after SET at commas outside parentheses."""
    parts: list[list[Token]] = [[]]
    depth = 0
    for token in tokens:
        if token.token_type == TokenType.L_PAREN:
            depth += 1
        elif token.token_type == TokenType.R_PAREN:
            depth -= 1
        elif token.token_type == TokenType.COMMA and depth == 0:
            parts.append([])
            continue
        parts[-1].append(token)
    return [part for part in parts if part]


def _classify_mysql_assignment(
    tokens: list[Token], sql: str, dialect: Dialect
) -> tuple[Category, str, set[str]]:
    """One assignment of a MySQL SET: category, note, called functions."""
    words = [token.text.upper() for token in tokens]
    scope = "SESSION"
    if words[0] == "@" and len(words) > 1:
        name = f"@{tokens[1].text}"
        rest = 2
    elif words[0] == "@@":
        if len(words) > 3 and words[2] == ".":
            scope, name, rest = words[1], tokens[3].text, 4
        else:
            name, rest = (tokens[1].text if len(tokens) > 1 else ""), 2
    elif words[0] in _MYSQL_SCOPES and len(words) > 1:
        scope = words[0]
        if scope in _MYSQL_SERVER_SCOPES:
            return Category.UNKNOWN, f"SET {scope} changes a server-wide setting", set()
        if words[1] == "@@" or words[1] == "TRANSACTION":
            return _classify_mysql_assignment(tokens[1:], sql, dialect)
        name, rest = tokens[1].text, 2
    else:
        name, rest = tokens[0].text, 1
    upper = name.upper()
    if scope in _MYSQL_SERVER_SCOPES:
        return Category.UNKNOWN, f"SET {scope} changes a server-wide setting", set()
    if upper in _CHARSET_WORDS or name.lower().startswith("character_set_"):
        values = [t.text.lower() for t in tokens[rest:] if t.text not in ("=", ":=", "SET")]
        if not values or values[0] not in _SAFE_CHARSETS:
            return (
                Category.UNKNOWN,
                "a character set other than utf8mb4, latin1 or ascii can change how strings end",
                set(),
            )
        return Category.SESSION, f"SET {upper}", set()
    if upper in _MYSQL_SET_WORDS:
        return _MYSQL_SET_WORDS[upper], f"SET {upper}", set()
    if name.lower() in dialect.guarded_settings:
        return Category.SESSION_PRIVILEGED, f"SET {name.lower()}", set()
    if name.lower() in _MYSQL_SET_VARIABLES:
        category, note = _MYSQL_SET_VARIABLES[name.lower()]
        return category, note, set()
    # The value: one token cannot call a function; anything longer is parsed.
    value = tokens[rest + 1 :] if len(tokens) > rest and words[rest] in ("=", ":=") else []
    if len(value) <= 1:
        return Category.SESSION, f"SET {name}", set()
    tree = _parse("SELECT " + sql[value[0].start : value[-1].end + 1], dialect)
    if tree is None:
        return Category.UNKNOWN, f"SET {name}: the value could not be parsed", set()
    return Category.SESSION, f"SET {name}", _function_names(tree)


def _classify_mysql_set(
    index: int, text: str, tokens: list[Token], sql: str, dialect: Dialect
) -> ClassifiedStatement:
    """MySQL SET: every assignment counts, the strictest category wins (RFC-0002)."""
    assignments = _split_assignments(tokens[1:])
    if not assignments:
        return ClassifiedStatement(index, text, Category.UNKNOWN, "SET", note="empty SET")
    results = [_classify_mysql_assignment(part, sql, dialect) for part in assignments]
    category = strictest([category for category, _, _ in results])
    note = next(note for result_category, note, _ in results if result_category == category)
    functions = set().union(*(functions for _, _, functions in results))
    return ClassifiedStatement(index, text, category, "SET", functions=functions, note=note)


def _tokenize(sql: str, dialect: Dialect) -> list[Token]:
    return sqlglot.Dialect.get_or_raise(dialect.sqlglot_dialect).tokenize(sql)


def _classify_explain(
    index: int, text: str, keyword: str, dialect: Dialect, *, analyze: bool = False
) -> ClassifiedStatement:
    """EXPLAIN reads, but EXPLAIN ANALYZE runs the inner statement, so it gets its category.

    `analyze=True` is MariaDB `ANALYZE <statement>`, which always runs the statement.
    """
    # The tokenizer may return the rest of a COMMAND statement as one string: tokenize it again.
    rest = text[len(keyword) :]
    try:
        tokens = _tokenize(rest, dialect)
    except SqlglotError:
        return ClassifiedStatement(
            index, text, Category.UNKNOWN, keyword, note="the SQL could not be parsed"
        )
    position = 0
    if position < len(tokens) and tokens[position].token_type == TokenType.L_PAREN:
        depth = 0
        for offset, token in enumerate(tokens[position:], start=position):
            if token.token_type == TokenType.L_PAREN:
                depth += 1
            elif token.token_type == TokenType.R_PAREN:
                depth -= 1
            elif token.text.upper() in ("ANALYZE", "ANALYSE"):
                analyze = True
            if depth == 0:
                position = offset + 1
                break
    while position < len(tokens):
        word = tokens[position].text.upper()
        if word in dialect.explain_options:
            analyze = analyze or word in ("ANALYZE", "ANALYSE")
            position += 1
        elif (
            word == "FORMAT"
            and position + 2 < len(tokens)
            and tokens[position + 1].token_type == TokenType.EQ
        ):
            position += 3  # MySQL FORMAT=JSON|TREE|TRADITIONAL
        else:
            break
    if position >= len(tokens):
        return ClassifiedStatement(index, text, Category.UNKNOWN, keyword, note="empty EXPLAIN")
    inner = _classify_one(index, rest[tokens[position].start :], tokens[position:], dialect)
    if analyze:
        inner.sql = text
        inner.keyword = keyword
        inner.note = f"{keyword} ANALYZE runs the statement ({inner.category})"
        if keyword == "ANALYZE":
            inner.note = f"ANALYZE runs the statement ({inner.category})"
        return inner
    if (
        inner.category == Category.UNKNOWN
        and dialect.explain_table
        and not inner.rejected
        and tokens[position].token_type in _IDENTIFIER_TOKENS
    ):
        return ClassifiedStatement(
            index, text, Category.READ, keyword, note="describes the columns of a table"
        )
    category = Category.UNKNOWN if inner.category == Category.UNKNOWN else Category.READ
    return ClassifiedStatement(
        index, text, category, keyword, functions=inner.functions, note=inner.note
    )


def _classify_one(
    index: int, text: str, tokens: list[Token], dialect: Dialect, sql: str | None = None
) -> ClassifiedStatement:
    """`sql` is the text that the token offsets refer to (default: `text` itself)."""
    keyword = tokens[0].text.upper()
    first = keyword.split()[0] if keyword.split() else keyword
    if sql is None:
        sql = " " * tokens[0].start + text

    if tokens[0].token_type == TokenType.BACKSLASH:
        return ClassifiedStatement(
            index,
            text,
            Category.UNKNOWN,
            "\\",
            note="psql meta-command; use the database parameter",
            rejected=True,
        )
    if first in dialect.rejected_keywords:
        return ClassifiedStatement(
            index,
            text,
            Category.UNKNOWN,
            first,
            note=dialect.rejected_keywords[first],
            rejected=True,
        )
    if first in dialect.explain_keywords:
        return _classify_explain(index, text, tokens[0].text, dialect)
    if (
        first == "ANALYZE"
        and dialect.analyze_runs_statement
        and len(tokens) > 1
        and tokens[1].text.upper() not in _ANALYZE_TABLE_WORDS
    ):
        return _classify_explain(index, text, tokens[0].text, dialect, analyze=True)
    if first == "SET" and dialect.set_syntax == "mysql":
        return _classify_mysql_set(index, text, tokens, sql, dialect)
    if first in dialect.keyword_categories:
        return ClassifiedStatement(index, text, dialect.keyword_categories[first], first)
    if keyword in ("SET", "RESET"):
        category, note = _classify_set(tokens, keyword, dialect)
        return ClassifiedStatement(index, text, category, keyword, note=note)
    if keyword == "LOCK":
        return ClassifiedStatement(index, text, Category.LOCK, keyword)
    if keyword in _TRANSACTION_KEYWORDS:
        if keyword == "START" and _words(tokens, 2) != ["START", "TRANSACTION"]:
            return ClassifiedStatement(index, text, Category.UNKNOWN, keyword)
        return ClassifiedStatement(index, text, Category.TRANSACTION, keyword)
    if keyword in _DDL_KEYWORDS:
        statement = ClassifiedStatement(index, text, Category.DDL, keyword)
        if keyword == "TRUNCATE":
            statement.full_table = [" ".join(token.text for token in tokens[1:]) or "?"]
        return statement
    if keyword == "COPY":
        words = {token.text.upper() for token in tokens}
        if "FROM" in words:
            return ClassifiedStatement(index, text, Category.DML, keyword)
        return ClassifiedStatement(
            index, text, Category.UNKNOWN, keyword, note="COPY TO writes outside the database"
        )
    if keyword in _PLAIN_READ_KEYWORDS:
        statement = ClassifiedStatement(index, text, Category.READ, keyword)
        where = next((t for t in tokens if t.token_type == TokenType.WHERE), None)
        if where is not None:
            # MySQL: SHOW … WHERE <expression> can call functions.
            tree = _parse(
                "SELECT 1 FROM t WHERE " + sql[where.end + 1 : tokens[-1].end + 1], dialect
            )
            if tree is None:
                statement.category = Category.UNKNOWN
                statement.note = "the WHERE of SHOW could not be parsed"
            else:
                statement.functions = _function_names(tree)
        return statement

    if keyword in _READ_KEYWORDS or keyword in _DML_KEYWORDS or keyword in dialect.dml_keywords:
        upper_words = {token.text.upper() for token in tokens}
        if "INTO" in upper_words and _FILE_WORDS & upper_words:
            return ClassifiedStatement(
                index,
                text,
                Category.UNKNOWN,
                keyword,
                note="SELECT … INTO OUTFILE/DUMPFILE writes a file on the database server",
            )
        # MySQL REPLACE has the syntax of INSERT, which sqlglot parses.
        parse_text = "INSERT" + text[len(keyword) :] if keyword in dialect.dml_keywords else text
        tree = _parse(parse_text, dialect)
        if tree is None:
            return ClassifiedStatement(
                index, text, Category.UNKNOWN, keyword, note="the SQL could not be parsed"
            )
        statement = ClassifiedStatement(index, text, Category.READ, keyword)
        statement.functions = _function_names(tree)
        statement.full_table = _unrestricted_tables(tree)
        statement.targets = _write_targets(tree)
        is_dml_keyword = keyword in _DML_KEYWORDS or keyword in dialect.dml_keywords
        if is_dml_keyword or _has_dml(tree):
            statement.category = Category.DML
            if not is_dml_keyword:
                statement.note = "data-modifying CTE"
        elif any(select.args.get("into") for select in tree.find_all(exp.Select)):
            statement.category = Category.DML
            statement.note = "SELECT … INTO writes its result into a table or variables"
        elif any(select.args.get("locks") for select in tree.find_all(exp.Select)):
            statement.category = Category.LOCK
            statement.note = "SELECT … FOR UPDATE/SHARE takes row locks"
        return statement

    return ClassifiedStatement(index, text, Category.UNKNOWN, keyword)


def classify(sql: str, dialect: Dialect) -> Classification:
    rejections = [reason for pattern, reason in dialect.rejected_patterns if pattern.search(sql)]
    try:
        parts = _split(sql, dialect)
    except SqlglotError as error:
        return Classification(statements=[], parse_error=str(error), rejections=rejections)
    statements = [
        _classify_one(index, text, tokens, dialect, sql)
        for index, (text, tokens) in enumerate(parts, start=1)
    ]
    return Classification(statements=statements, rejections=rejections)


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def _describe(statement: ClassifiedStatement) -> str:
    text = " ".join(statement.sql.split())
    if len(text) > 80:
        text = text[:80] + "…"
    note = f" ({statement.note})" if statement.note else ""
    return f"statement {statement.index} [{statement.category}{note}]: {text}"


def _check_rejections(classification: Classification) -> None:
    if classification.rejections:
        raise PolicyError("Rejected: " + "; ".join(classification.rejections) + ".")


def check_query(classification: Classification, dialect: Dialect) -> None:
    """Raise PolicyError unless every statement only reads (rules for the `query` tool)."""
    _check_rejections(classification)
    if classification.parse_error:
        raise PolicyError(
            f"The SQL could not be split into statements: {classification.parse_error}"
        )
    if not classification.statements:
        raise PolicyError("The SQL contains no statement.")
    problems = []
    for statement in classification.statements:
        if statement.category not in READ_CATEGORIES:
            problems.append(_describe(statement))
            continue
        forbidden = sorted(
            name for name in statement.functions if _matches(name, dialect.side_effect_functions)
        )
        if forbidden:
            problems.append(
                f"statement {statement.index} calls functions with side effects:"
                f" {', '.join(forbidden)}"
            )
    if problems:
        raise PolicyError(
            "The query tool runs only read statements. Rejected: "
            + "; ".join(problems)
            + ". Use the execute tool for statements that change data or session state."
        )


class ExecuteMode(StrEnum):
    NONE = "none"
    EXPLICIT = "explicit"
    ATOMIC = "atomic"
    DRY_RUN = "dry_run"


@dataclass
class ExecutePlan:
    mode: ExecuteMode
    warnings: list[str]


def check_execute(
    classification: Classification,
    dialect: Dialect,
    *,
    allow_write: bool,
    allow_ddl: bool,
    allow_full_table: bool,
    atomic: bool,
    dry_run: bool,
    profile_name: str,
) -> ExecutePlan:
    """Raise PolicyError if `execute` must not run the SQL; return the mode and warnings."""
    if not allow_write:
        raise PolicyError(f"Profile {profile_name!r} is read only (allow_write = false).")
    _check_rejections(classification)
    if classification.parse_error:
        raise PolicyError(
            f"The SQL could not be split into statements: {classification.parse_error}"
        )
    statements = classification.statements
    if not statements:
        raise PolicyError("The SQL contains no statement.")
    if atomic and dry_run:
        raise PolicyError("Use either atomic or dry_run, not both: dry_run is already atomic.")
    if dry_run and not dialect.supports_dry_run:
        raise PolicyError(f"dry_run is not supported for the {dialect.adminer_driver} driver.")

    problems: list[str] = []
    for statement in statements:
        if statement.rejected:
            problems.append(_describe(statement))
        elif statement.category in DDL_CATEGORIES and not allow_ddl:
            problems.append(
                f"{_describe(statement)} needs allow_ddl = true in profile {profile_name!r}"
            )
        if statement.full_table and not allow_full_table:
            tables = ", ".join(statement.full_table)
            problems.append(
                f"statement {statement.index} changes every row of {tables} (no restricting WHERE);"
                " add a WHERE condition, or set allow_full_table = true if this is intended"
            )
        if (atomic or dry_run) and statement.category == Category.TRANSACTION:
            problems.append(
                f"statement {statement.index} controls the transaction ({statement.keyword});"
                " atomic and dry_run manage the transaction themselves"
            )
        if (
            (atomic or dry_run)
            and statement.category in DDL_CATEGORIES
            and not dialect.transactional_ddl
        ):
            problems.append(f"statement {statement.index} is DDL, which commits implicitly here")
        if dry_run:
            lasting = sorted(
                name
                for name in statement.functions
                if _matches(name, dialect.non_rollbackable_functions)
            )
            if lasting:
                problems.append(
                    f"statement {statement.index} calls functions whose effects a rollback does"
                    f" not undo: {', '.join(lasting)}"
                )
    if problems:
        raise PolicyError("Rejected: " + "; ".join(problems) + ".")

    warnings: list[str] = []
    mode = ExecuteMode.DRY_RUN if dry_run else ExecuteMode.ATOMIC if atomic else ExecuteMode.NONE
    if mode == ExecuteMode.NONE and Category.TRANSACTION in classification.categories():
        mode = ExecuteMode.EXPLICIT
        if transaction_open_at_end(statements, dialect):
            warnings.append(
                "The SQL starts a transaction without COMMIT. Adminer rolls it back at the end of"
                " the request, so its changes will not be saved."
            )
    return ExecutePlan(mode=mode, warnings=warnings)


def transaction_open_at_end(
    statements: list[ClassifiedStatement], dialect: Dialect, failed: int | None = None
) -> bool:
    """Whether a transaction is still open after the statements that ran (ADR-0017).

    Statements from `failed` on did not run (error_stops). `BEGIN`/`START TRANSACTION` open a
    transaction, `COMMIT`/`ROLLBACK` close it, and the dialect's implicit-commit statements
    close it too. With `SET autocommit = 0` (MySQL), every statement after a commit opens a
    new transaction; `SET autocommit = 1` commits.
    """
    open_transaction = False
    autocommit_off = False
    for statement in statements:
        if failed is not None and statement.index >= failed:
            break
        word = statement.keyword.split()[0] if statement.keyword else ""
        words = statement.sql.upper().split()
        ended = False
        if statement.category == Category.TRANSACTION and word in _TRANSACTION_START:
            open_transaction = True
            continue
        if statement.category == Category.TRANSACTION and word in _TRANSACTION_END:
            if not (word == "ROLLBACK" and "TO" in words[1:3]):  # ROLLBACK TO SAVEPOINT
                open_transaction, ended = False, True
        elif word == "SET" and statement.category == Category.TRANSACTION:
            autocommit_off = bool(_AUTOCOMMIT_OFF.search(statement.sql))
            ended = True  # the next statement opens the transaction, not this one
            if not autocommit_off:
                open_transaction = False
        elif word in dialect.implicit_commit_keywords and not (
            word == "ANALYZE" and statement.category != Category.DDL  # MariaDB ANALYZE SELECT
        ):
            open_transaction, ended = False, True
        if autocommit_off and not ended:
            open_transaction = True
    return open_transaction
