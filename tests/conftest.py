import pytest

from hai_surface import dnd, morning, talks


@pytest.fixture(autouse=True)
def talks_in_tmp(monkeypatch, tmp_path):
    """Every chat turn saves the talk (talks.py): never into the owner's state."""
    monkeypatch.setattr(talks, "talks_dir", lambda: tmp_path / "talks")


@pytest.fixture(autouse=True)
def prospects_in_tmp(monkeypatch, tmp_path):
    """The Morning read reaches the vault and the suggestion store (prospects.py):
    never the owner's."""
    monkeypatch.setenv("HAI_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("HAI_PROSPECT_STATE", str(tmp_path / "prospect"))
    monkeypatch.delenv("HAI_MORNING_LINKS", raising=False)
    # The clash rule reads the calendar cache of the first Thunderbird profile it finds.
    monkeypatch.setattr(morning, "THUNDERBIRD", tmp_path / "thunderbird")
    monkeypatch.delenv(morning.PROFILE_ENV, raising=False)


@pytest.fixture(autouse=True)
def dnd_in_tmp(monkeypatch, tmp_path):
    """The gateway reads do not disturb at start and writes it on a change: never the owner's."""
    monkeypatch.setattr(dnd, "DND_FILE", tmp_path / "state" / "dnd.json")
