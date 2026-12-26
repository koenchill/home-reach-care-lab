"""A request is answered only after its transaction has committed, so a success is never followed by a lost change."""

from __future__ import annotations

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.exc import StaleDataError

from homereach.persistence import models as M

from .apihelp import Env


@pytest.fixture()
def env() -> Env:
    e = Env()
    e.init()
    return e


def test_a_change_that_cannot_be_committed_is_not_reported_as_done(env: Env):
    version = env.call("GET", "/referrals/S-101").json()["version"]
    failing = {"on": True}

    def lost_connection(_session) -> None:
        if failing["on"]:
            raise OperationalError("COMMIT", {}, Exception("connection lost"))

    event.listen(env.app.state.session_factory, "before_commit", lost_connection)
    try:
        r = env.call("POST", "/referrals/S-101/holds", json={
            "hold_reason": "awaiting callback", "rationale": "family asked to wait", "expected_version": version})
    finally:
        failing["on"] = False
    assert r.status_code == 503, r.text  # it used to answer 201 and then lose the change
    assert r.json()["error"]["code"] == "storage_unavailable"
    after = env.call("GET", "/referrals/S-101").json()
    assert after["state"] == "ready" and after["version"] == version


def test_a_write_based_on_an_old_copy_is_refused(env: Env):
    """The guard under every version check: the database refuses an update to a version that has moved on."""
    with env.session() as s:
        ref = s.get(M.Referral, "S-101")
        s.execute(M.Referral.__table__.update().where(M.Referral.__table__.c.id == "S-101").values(version=ref.version + 1))
        ref.state, ref.version = "closed", ref.version + 1
        with pytest.raises(StaleDataError):
            s.flush()
        s.rollback()
