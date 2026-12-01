"""Run migrations against the same async driver and DSN as the application."""

import asyncio

import sqlalchemy as sa
from alembic import context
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

# SQLite FTS5 maintains its own shadow tables.
FTS_TABLES = frozenset(f"vault_fts{suffix}" for suffix in ("", "_data", "_idx", "_content", "_docsize", "_config"))
LEGACY_HEAD = "c9d0e1f2a3b4"


def include_name(name, type_, parent_names):
    return type_ != "table" or name not in FTS_TABLES


def compare_legacy_type(_context, _reflected, _model, reflected_type, model_type):
    if isinstance(reflected_type, sa.DateTime) and isinstance(model_type, UTCDateTime):
        return False
    return None


def include_legacy_object(obj, name, type_, reflected, compare_to):
    # These columns are introduced after the legacy schema was shipped.
    return not (
        type_ == "column"
        and not reflected
        and compare_to is None
        and (obj.table.name, name) in {
            ("lic_clients", "is_active"),
            ("lic_clients", "token_version"),
            ("lic_licenses", "mode"),
        }
    )


def adopt_legacy_schema(connection):
    legacy = MigrationContext.configure(connection, opts={
        "include_name": include_name,
        "include_object": include_legacy_object,
        "compare_type": compare_legacy_type,
    })
    if legacy.get_current_heads():
        return
    differences = compare_metadata(legacy, Base.metadata)
    if differences:
        raise RuntimeError(f"Unversioned database does not match the legacy site schema: {differences}")
    legacy.stamp(ScriptDirectory.from_config(context.config), LEGACY_HEAD)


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
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(dialect_name=engine.dialect.name, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run())
