"""Service checks that need no Adminer (ADR-0015)."""

from __future__ import annotations

import pytest

from adminer_mcp.config import Config, Profile
from adminer_mcp.errors import PolicyError
from adminer_mcp.models import ServerInfo
from adminer_mcp.service import AdminerService


def mysql_service(sql_mode: str) -> AdminerService:
    profile = Profile.model_validate(
        {
            "name": "shop",
            "url": "https://adminer.test/adminer.php",
            "driver": "mysql",
            "server": "db",
            "username": "u",
            "password": {"env": "UNUSED"},
            "database": "shop",
            "allow_write": True,
        }
    )
    service = AdminerService(Config(default_profile="shop", profiles={"shop": profile}))
    service._client(profile).server_info = ServerInfo(
        database="shop", user="u", version="8.4.0", sql_mode=sql_mode, flavor="mysql"
    )
    return service


@pytest.mark.parametrize("sql_mode", ["NO_BACKSLASH_ESCAPES", "REAL_AS_FLOAT,ANSI_QUOTES,ANSI"])
async def test_backslash_is_rejected_when_the_server_splits_differently(sql_mode: str) -> None:
    service = mysql_service(sql_mode)
    with pytest.raises(PolicyError, match="split SQL with backslashes differently"):
        await service.query("SELECT 'a\\\\'", None, None, None, None)
    with pytest.raises(PolicyError, match="split SQL with backslashes differently"):
        await service.execute("INSERT INTO t VALUES ('a\\\\')", False, False, False, *[None] * 4)
    await service.shutdown()
