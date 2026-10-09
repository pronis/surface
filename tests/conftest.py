import pytest

from hai_surface import talks


@pytest.fixture(autouse=True)
def talks_in_tmp(monkeypatch, tmp_path):
    """Every chat turn saves the talk (talks.py): never into the owner's state."""
    monkeypatch.setattr(talks, "talks_dir", lambda: tmp_path / "talks")
