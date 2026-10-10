from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from app.persistence.db import create_db_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(database_url: str) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


def test_migration_history_has_single_head() -> None:
    script = ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "alembic.ini")))
    assert len(script.get_heads()) == 1


@pytest.mark.postgres
def test_upgrade_head_then_downgrade_base(postgres_url: str) -> None:
    config = _alembic_config(postgres_url)
    head = ScriptDirectory.from_config(config).get_current_head()

    command.upgrade(config, "head")
    engine = create_db_engine(postgres_url)
    try:
        with engine.connect() as connection:
            version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert version == head

        command.downgrade(config, "base")
        with engine.connect() as connection:
            remaining = connection.execute(text("SELECT count(*) FROM alembic_version")).scalar()
        assert remaining == 0
    finally:
        engine.dispose()
