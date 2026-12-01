"""Recorded Adminer responses, per Adminer version and backend (RFC-0003).

Layout: tests/fixtures/adminer-<version>/<backend>/<name>.html, where the backend is one of
pgsql, pgsql-pdo, mysql, mysql-pdo, mariadb, mariadb-pdo. Tests run over every version
directory, or over the ones listed in ADMINER_FIXTURE_DIRS (comma-separated paths), so the
canary can check fixtures recorded from a new Adminer release with the same assertions.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

PG_BACKENDS = ("pgsql", "pgsql-pdo")
MYSQL_BACKENDS = ("mysql", "mysql-pdo", "mariadb", "mariadb-pdo")


@dataclass(frozen=True)
class FixtureSet:
    path: Path

    @property
    def version(self) -> str:
        return self.path.parent.name.removeprefix("adminer-")

    @property
    def backend(self) -> str:
        return self.path.name

    @property
    def pdo(self) -> bool:
        return self.backend.endswith("-pdo")

    @property
    def mariadb(self) -> bool:
        return self.backend.startswith("mariadb")

    def load(self, name: str) -> str:
        return (self.path / f"{name}.html").read_text(encoding="utf-8")


def version_dirs() -> list[Path]:
    configured = os.environ.get("ADMINER_FIXTURE_DIRS", "").strip()
    if configured:
        return [Path(item.strip()) for item in configured.split(",") if item.strip()]
    return sorted(FIXTURES.glob("adminer-*"))


def fixture_sets(*backends: str) -> list[FixtureSet]:
    return [
        FixtureSet(directory / backend)
        for directory in version_dirs()
        for backend in backends
        if (directory / backend).is_dir()
    ]


def fixture_params(*backends: str) -> list[object]:
    sets = fixture_sets(*backends)
    if not sets:
        raise RuntimeError(f"No fixtures for {backends} in {version_dirs()}")
    return [pytest.param(item, id=f"{item.version}/{item.backend}") for item in sets]


_ERROR_DIV = re.compile(r"(<div class='error'>)(.*?)(</div>)", re.S)


def replace_page_error(html: str, message: str) -> str:
    """Replace the text of the first page-level error (`div.error`)."""
    replaced, count = _ERROR_DIV.subn(lambda m: m.group(1) + message + m.group(3), html, count=1)
    assert count == 1, "no div.error in the fixture"
    return replaced
