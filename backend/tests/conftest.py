import pytest

from app import users
from app.services import cache


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch):
    """Tests never read or write the real cache file in backend/data."""
    monkeypatch.setattr(cache, "_store", {})
    monkeypatch.setattr(cache, "_loaded", True)
    monkeypatch.setattr(cache, "_save", lambda: None)


@pytest.fixture(autouse=True)
def temp_db(monkeypatch, tmp_path):
    """Tests never touch the real database in backend/data."""
    monkeypatch.setattr(users, "DB_PATH", tmp_path / "test.db")
