import pytest

from agentops.config import Settings


def test_database_url_is_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://a:b@db:5432/x")
    assert Settings().database_url == "postgresql+psycopg://a:b@db:5432/x"
