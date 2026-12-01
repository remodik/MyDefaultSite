import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

import psycopg2
import pytest

ROOT = Path(__file__).resolve().parents[2]
MASTER = "a7b8c9d0e1f2"
PR_HEAD = "f2a3b4c5d6e7"


@pytest.fixture(params=["sqlite", "postgresql"])
def database(request, tmp_path):
    if request.param == "sqlite":
        path = tmp_path / "upgrade.db"
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            yield f"sqlite+aiosqlite:///{path}", connection
        return

    url = os.getenv("TEST_MIGRATIONS_POSTGRES_URL")
    if not url:
        pytest.skip("Set TEST_MIGRATIONS_POSTGRES_URL to a disposable PostgreSQL database")
    schema = f"site_migration_test_{uuid4().hex}"
    with closing(psycopg2.connect(url)) as connection:
        connection.autocommit = True
        cursor = connection.cursor()
        cursor.execute(f'CREATE SCHEMA "{schema}"')
        try:
            cursor.execute(f'SET search_path TO "{schema}"')
            cursor.execute("SET TIME ZONE 'America/New_York'")
            parsed = urlsplit(url)
            settings = parse_qsl(parsed.query) + [("search_path", schema), ("timezone", "America/New_York")]
            yield parsed._replace(query=urlencode(settings)).geturl(), cursor
        finally:
            cursor.execute(f'DROP SCHEMA "{schema}" CASCADE')
            cursor.close()


def migrate(url, *args, succeeds=True):
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT, env={**os.environ, "DATABASE_URL": url},
        text=True, capture_output=True, timeout=45,
    )
    assert (result.returncode == 0) == succeeds, result.stdout + result.stderr
    return result


def scalar(connection, statement):
    result = connection.execute(statement)
    return (result or connection).fetchone()[0]


@pytest.mark.parametrize("revision", [MASTER, PR_HEAD])
def test_upgrade_preserves_existing_users_and_reset_links(database, revision):
    url, connection = database
    migrate(url, "upgrade", revision)
    created = "2024-06-01 11:15:00"
    stored_time = created + "+00" if revision == PR_HEAD and url.startswith("postgresql:") else created
    connection.execute(
        "INSERT INTO users (id, username, email, password_hash, role, created_at) "
        f"VALUES ('test-user', 'user', 'user@example.com', 'old-hash', 'user', '{stored_time}')"
    )
    connection.execute(
        "INSERT INTO password_resets (id, user_id, code, created_at, expires_at, used) VALUES "
        f"('old-link', 'test-user', 'existing-reset-code', '{created}', '2040-01-03 15:00:00', false)"
    )
    migrate(url, "upgrade", "head")
    migrate(url, "current", "--check-heads")
    migrate(url, "check")
    assert scalar(connection, "SELECT username FROM users") == "user"
    assert scalar(connection, "SELECT auth_version FROM users") is None
    stored = scalar(connection, "SELECT code FROM password_resets")
    assert stored == "sha256:" + sha256(b"existing-reset-code").hexdigest()
    assert not scalar(connection, "SELECT used FROM password_resets")
    time = scalar(connection, "SELECT created_at FROM users")
    if isinstance(time, datetime):
        assert time.isoformat() == "2024-06-01T07:15:00-04:00"
    else:
        assert time == created


def test_upgrade_reports_duplicate_and_orphan_and_rolls_back(database):
    url, connection = database
    migrate(url, "upgrade", MASTER)
    connection.execute("DROP INDEX ix_licenses_key")
    connection.execute(
        "INSERT INTO licenses (id, key, used, created_at, user_id) VALUES "
        "(1, 'duplicate', false, '2024-01-01', 'missing-user'), "
        "(2, 'duplicate', false, '2024-01-02', null)"
    )
    failure = migrate(url, "upgrade", "head", succeeds=False)
    assert "Resolve duplicate values in licenses.key" in failure.stderr
    assert scalar(connection, "SELECT version_num FROM alembic_version") == MASTER
    connection.execute("UPDATE licenses SET key = 'distinct' WHERE id = 2")
    failure = migrate(url, "upgrade", "head", succeeds=False)
    assert "Resolve licenses.user_id references to missing users" in failure.stderr
    assert scalar(connection, "SELECT version_num FROM alembic_version") == MASTER

    connection.execute("UPDATE licenses SET user_id = null WHERE id = 1")
    connection.execute("CREATE UNIQUE INDEX ix_licenses_key ON licenses (key)")
    migrate(url, "upgrade", "head")
    assert scalar(connection, "SELECT count(*) FROM licenses") == 2
    migrate(url, "check")


def test_upgrade_from_original_license_only_revision(database):
    url, connection = database
    migrate(url, "upgrade", "a1b2c3d4e5f6")
    # Before this PR the first migration could be applied before the site had run.
    for table in (
        "purchases", "files", "direct_messages", "conversation_reads", "user_profiles", "projects",
        "password_resets", "course_parts", "conversations", "chat_messages", "admin_reset_requests",
        "works", "users", "services", "courses",
    ):
        connection.execute(f"DROP TABLE {table}")
    connection.execute(
        "INSERT INTO licenses (key, used, created_at) VALUES ('old-license', false, '2024-01-01')"
    )
    migrate(url, "upgrade", "head")
    assert scalar(connection, "SELECT key FROM licenses") == "old-license"
    assert scalar(connection, "SELECT count(*) FROM users") == 0
    migrate(url, "check")
