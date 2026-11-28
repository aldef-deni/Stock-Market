import os
from pathlib import Path

import pytest

from aldef.core.config import PROJECT_ROOT, load_config
from aldef.core.db import make_engine, upgrade


@pytest.fixture(scope="session")
def cfg():
    return load_config(PROJECT_ROOT, load_env=False)


@pytest.fixture()
def engine():
    """SQLite in-memory yang sudah dimigrasi (lapisan SQLAlchemy sama dengan MySQL)."""
    e = make_engine("sqlite://")
    upgrade(e)
    yield e
    e.dispose()


@pytest.fixture()
def mysql_engine():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url or not url.startswith("mysql"):
        pytest.skip("TEST_DATABASE_URL (MySQL) tidak di-set")
    e = make_engine(url)
    upgrade(e)
    yield e
    e.dispose()


@pytest.fixture()
def tmp_logs(tmp_path: Path) -> Path:
    p = tmp_path / "logs"
    p.mkdir()
    return p
