"""Use a temporary site database and vault for the entire test suite."""

import os
import sys
import tempfile
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND))
sys.path.insert(1, str(_BACKEND.parent))
_STATE = tempfile.TemporaryDirectory(prefix="mydefaultsite-tests-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_STATE.name}/test.db"
os.environ["VAULT_DIR"] = f"{_STATE.name}/vault"
os.environ["VAULT_WATCH"] = "off"
os.environ["SECRET_KEY"] = "test-secret-key-for-backend-tests"
os.environ["LICENSE_ADMIN_SECRET"] = "synthetic-license-admin-secret"
os.environ["LICENSE_SECRET"] = "synthetic-license-signing-key"
os.environ["REDIS_URL"] = ""
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["ALLOWED_HOSTS"] = "testserver"


def pytest_sessionstart(session):
    from alembic.config import Config

    from alembic import command

    command.upgrade(Config(str(_BACKEND.parent / "alembic.ini")), "head")
