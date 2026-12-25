import pytest

from dboc import sqlwire


@pytest.fixture(autouse=True)
def _no_controller_left_behind(monkeypatch):
    """The Controller of one test must not be asked about the servers of the next."""
    monkeypatch.setattr(sqlwire, "trust", None)


@pytest.fixture
def verified(monkeypatch):
    """Stand-in servers whose certificate is taken for verified: the console sends nothing to others."""
    class Trust:
        def connect(self, make, host, port, until=None):
            w = make(None, None)
            if isinstance(w, sqlwire.Connection):
                w.pin = "taken for verified"
            return w
    monkeypatch.setattr(sqlwire, "trust", Trust())
