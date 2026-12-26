"""An application account that DBOC says is gone is gone: on every database, in every ProxySQL, and with its open connections (stand-in nodes, 모의 검증)."""
import pytest

from dboc.db import jloads

from fakes import lab  # noqa: F401

PASSWORD = "synthetic-app-password"


def users(lab):
    return jloads(lab.svc.db.one("SELECT desired_json FROM proxy_layers WHERE id=?", (lab.layer,))["desired_json"], {})["users"]


@pytest.fixture
def app_user(lab):
    lab.cluster(proxies=2)
    j = lab.go("proxy-user", layer_id=lab.layer, action="add", username="shopapp", database="shop", privileges="rw", secret_password=PASSWORD)
    assert j["status"] == "succeeded", j["error"]
    for n in dbs(lab):
        assert {u for u, _ in n.accounts} >= {"shopapp"}
        n.sessions = [("shopapp", "192.0.2.41"), ("shopapp", "192.0.2.42"), ("other", "192.0.2.41")]
    return lab


def dbs(lab):
    return [n for k, n in lab.n.items() if k.startswith("db-")]


def remove(lab):
    return lab.go("proxy-user", layer_id=lab.layer, action="remove", username="shopapp")


def test_the_open_connections_of_a_removed_user_end(app_user):
    """DROP USER leaves them open, and ProxySQL keeps them for hours."""
    lab = app_user
    assert remove(lab)["status"] == "succeeded"
    for n in dbs(lab):
        assert not [a for a in n.accounts if a[0] == "shopapp"] and n.sessions == [("other", "192.0.2.41")]
    assert not users(lab) and all("shopapp" not in lab.n[p].live_users for p in ("px-01", "px-02"))


@pytest.mark.parametrize("where", ["px-02", "db-03"])
def test_a_place_that_could_not_be_reached_is_named_and_can_be_done_later(app_user, where):
    lab = app_user
    lab.n[where].reach = False
    j = remove(lab)
    assert j["status"] == "failed" and where in j["error"], (j["status"], j["error"])
    assert "shopapp" not in lab.n["px-01"].live_users and not any(u == "shopapp" for u, _ in lab.n["db-01"].accounts), "everywhere else it is gone"
    assert [u["name"] for u in users(lab)] == ["shopapp"], "not forgotten"
    lab.n[where].reach = True
    assert remove(lab)["status"] == "succeeded" and not users(lab)
    assert "shopapp" not in lab.n["px-02"].live_users and not any(u == "shopapp" for u, _ in lab.n["db-03"].accounts)


def test_a_new_configuration_brings_no_removed_user_back(app_user):
    """The user is half removed, or was removed by a version that forgot the ProxySQL which was off."""
    from dboc.proxysql import jobs
    lab = app_user
    lab.n["px-02"].reach = False
    remove(lab)
    lab.n["px-02"].reach = True
    lab.n["px-02"].users["older"] = "dboc"
    lab.n["px-02"].users["by-hand"] = ""
    lab.mp.setattr(jobs, "verify_layer", _nothing)
    lab.mp.setattr(jobs, "ensure_probe_table", _nothing)
    j = lab.go("proxy-configure", layer_id=lab.layer)
    assert j["status"] == "succeeded", j["error"]
    for p in ("px-01", "px-02"):
        assert not {"shopapp", "older"} & lab.n[p].live_users
    assert "by-hand" in lab.n["px-02"].live_users, "what DBOC did not make stays"


async def _nothing(*_):
    return "-"
