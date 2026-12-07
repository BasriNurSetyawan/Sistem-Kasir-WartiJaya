from logging.config import fileConfig
from pathlib import Path
import sys

from alembic import context
from flask import current_app, has_app_context


def _ensure_app():
    if has_app_context():
        return current_app._get_current_object()
    root_dir = str(Path(__file__).resolve().parents[1])
    if root_dir not in sys.path:
        sys.path.insert(0, root_dir)
    from app import create_app

    app = create_app()
    app.app_context().push()
    return app


app = _ensure_app()
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = app.extensions['migrate'].db.metadata


def run_migrations_offline():
    context.configure(
        url=app.config['SQLALCHEMY_DATABASE_URI'],
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={'paramstyle': 'named'},
        compare_type=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    connectable = app.extensions['migrate'].db.engine
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
