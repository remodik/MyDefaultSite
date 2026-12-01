import pytest
from database import database_connection


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+asyncpg"])
@pytest.mark.parametrize("mode", ["disable", "prefer", "require", "verify-full"])
def test_postgresql_options_reach_asyncpg(scheme, mode):
    dsn = f"://alice:p%40ss@[::1]:5432/site?sslmode={mode}&application_name=site"
    url, options = database_connection(scheme + dsn)
    assert url == "postgresql+asyncpg://"
    assert options == {"dsn": "postgresql" + dsn, "ssl": mode}


def test_default_does_not_force_tls_and_sqlite_options_are_preserved():
    _, options = database_connection("postgresql://localhost/site?application_name=site")
    assert options == {"dsn": "postgresql://localhost/site?application_name=site"}
    sqlite = "sqlite+aiosqlite:///file:cache?mode=memory&uri=true"
    assert database_connection(sqlite) == (sqlite, {})
