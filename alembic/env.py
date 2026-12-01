"""Run migrations against the same async driver and DSN as the application."""

import asyncio

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from automute import models as _automute_models  # noqa: F401
from core.time import UTCDateTime
from database import Base, engine
from license import models as _legacy_license_models  # noqa: F401
from licensing import models as _licensing_models  # noqa: F401
from vault import agents as _vault_agents  # noqa: F401
from vault import models as _vault_models  # noqa: F401

from alembic import context

# SQLite FTS5 maintains its own shadow tables.
FTS_TABLES = frozenset(f"vault_fts{suffix}" for suffix in ("", "_data", "_idx", "_content", "_docsize", "_config"))
LEGACY_HEAD = "c9d0e1f2a3b4"
MASTER_HEAD = "a7b8c9d0e1f2"


def is_vault_table(name):
    return name == "api_tokens" or name.startswith("vault_")


def include_name(name, type_, parent_names):
    return type_ != "table" or name not in FTS_TABLES


def compare_legacy_type(_context, _reflected, _model, reflected_type, model_type):
    if isinstance(reflected_type, sa.DateTime) and isinstance(model_type, UTCDateTime):
        return False
    return None


def include_legacy_object(has_vault, obj, name, type_, reflected, compare_to):
    if reflected or compare_to is not None:
        return True
    if type_ == "table":
        return name != "revoked_sessions" and (has_vault or not is_vault_table(name))
    if type_ == "column":
        return (obj.table.name, name) not in {
            ("lic_clients", "is_active"),
            ("lic_clients", "token_version"),
            ("lic_licenses", "mode"),
            ("users", "auth_version"),
        }
    return type_ != "index" or name != "ix_password_resets_code"


def adopt_legacy_schema(connection):
    has_vault = any(is_vault_table(name) for name in sa.inspect(connection).get_table_names())
    target = LEGACY_HEAD if has_vault else MASTER_HEAD
    legacy = MigrationContext.configure(connection, opts={
        "include_name": include_name,
        "include_object": lambda *args: include_legacy_object(has_vault, *args),
        "compare_type": compare_legacy_type,
    })
    scripts = ScriptDirectory.from_config(context.config)
    heads = legacy.get_current_heads()
    if heads == (target,):
        return
    older_revisions = {rev.revision for rev in scripts.walk_revisions("base", target)}
    if len(heads) > 1 or any(head not in older_revisions for head in heads):
        raise RuntimeError(f"Cannot adopt database at Alembic revisions {heads} as {target}")
    differences = compare_metadata(legacy, Base.metadata)
    if differences:
        raise RuntimeError(f"Database does not match the legacy site schema at {target}: {differences}")
    legacy.stamp(scripts, target)


def migrate(connection):
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_name=include_name,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        if context.get_x_argument(as_dictionary=True).get("adopt_legacy") == "true":
            adopt_legacy_schema(connection)
        context.run_migrations()


async def run():
    try:
        async with engine.begin() as connection:
            if connection.dialect.name == "sqlite":
                # The sqlite3 driver's legacy transaction mode auto-commits DDL outside BEGIN.
                await connection.exec_driver_sql("BEGIN")
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(dialect_name=engine.dialect.name, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run())
