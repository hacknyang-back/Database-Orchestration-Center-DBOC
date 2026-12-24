import pytest

from dboc import sqlwire


@pytest.fixture(autouse=True)
def _no_controller_left_behind(monkeypatch):
    """The Controller of one test must not be asked about the servers of the next."""
    monkeypatch.setattr(sqlwire, "trust", None)
