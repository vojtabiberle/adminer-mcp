"""Integration tests against the Docker environment (docker/compose.yml, RFC-0003).

Selection: IT_BACKENDS (default all: pgsql, mysql, mariadb) and IT_ADMINER (native|pdo).
Without a reachable Adminer, all integration tests are skipped. A selected backend whose
database server does not answer fails, so that a missing service never turns green.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from adminer_mcp.client import TESTED_VERSIONS
from adminer_mcp.config import Config, load_config
from adminer_mcp.service import AdminerService

from .backends import (
    ADMINER_URL,
    EXPECTED_ADMINER_VERSION,
    EXPECTED_SERVER_VERSION,
    Backend,
    profiles_toml,
    selected_backends,
)

_checked: set[str] = set()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "tests/integration" in str(item.path):
            item.add_marker(pytest.mark.integration)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "backend" not in metafunc.fixturenames:
        return
    wanted = getattr(metafunc.module, "BACKENDS", None)
    backends = [b for b in selected_backends() if wanted is None or b.name in wanted]
    metafunc.parametrize(
        "backend",
        [pytest.param(b, id=b.name, marks=getattr(pytest.mark, b.name)) for b in backends],
    )


@pytest.fixture(scope="session", autouse=True)
def _adminer_available() -> None:
    try:
        httpx.get(ADMINER_URL, timeout=3)
    except httpx.HTTPError:
        pytest.skip(
            f"Adminer test environment is not running at {ADMINER_URL}"
            " (docker compose -f docker/compose.yml up)"
        )


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: Backend) -> Config:
    monkeypatch.setenv("IT_READER_PW", "reader-test-pw")
    monkeypatch.setenv("IT_WRITER_PW", "writer-test-pw")
    monkeypatch.setenv("IT_ADMIN_PW", backend.admin_password)
    monkeypatch.setenv("IT_WRONG_PW", "wrong-password")
    path = tmp_path / "profiles.toml"
    path.write_text(profiles_toml(backend), encoding="utf-8")
    return load_config(env={}, path=path)


@pytest.fixture
async def service(config: Config, backend: Backend) -> AsyncIterator[AdminerService]:
    service = AdminerService(config)
    try:
        if backend.name not in _checked:
            await _check_versions(service, backend)
            _checked.add(backend.name)
        yield service
    finally:
        await service.shutdown()


async def _check_versions(service: AdminerService, backend: Backend) -> None:
    """The tests talk to the expected Adminer and server versions (RFC-0003)."""
    info = await service.server_info("reader")
    assert info["adminer_version"] == EXPECTED_ADMINER_VERSION, (
        f"Adminer {info['adminer_version']} answers, expected {EXPECTED_ADMINER_VERSION}"
    )
    untested = [w for w in info["warnings"] if "is not tested" in w]
    assert bool(untested) == (EXPECTED_ADMINER_VERSION not in TESTED_VERSIONS)
    if EXPECTED_SERVER_VERSION:
        version = str(info["version"])
        assert version.startswith(EXPECTED_SERVER_VERSION) or (
            backend.name == "pgsql" and f"PostgreSQL {EXPECTED_SERVER_VERSION}" in version
        ), f"{backend.name} {version} answers, expected {EXPECTED_SERVER_VERSION}"


def clean(warnings: list[str]) -> list[str]:
    """Warnings without the "untested Adminer version" one (the canary runs new versions)."""
    return [warning for warning in warnings if "is not tested" not in warning]
