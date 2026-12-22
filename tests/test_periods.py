from datetime import datetime, timedelta, timezone

import pytest

from app.periods import add_months, monthly_period_containing
from tests.conftest import add_usage, make_tenant, post_event, stripe_subscription


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


# ---- pure date logic -------------------------------------------------------

@pytest.mark.parametrize("months, expected", [
    (1, utc(2026, 2, 28)),   # clamped: February has no 31st
    (2, utc(2026, 3, 31)),   # back to 31: computed from the ORIGINAL anchor
    (13, utc(2027, 2, 28)),
])
def test_add_months_clamps_without_drifting(months, expected):
    assert add_months(utc(2026, 1, 31), months) == expected


def test_leap_year():
    assert add_months(utc(2028, 1, 29), 1) == utc(2028, 2, 29)


def test_period_is_half_open():
    anchor = utc(2026, 1, 10, 9, 30)
    start, end = monthly_period_containing(anchor, utc(2026, 2, 10, 9, 30))  # exactly a boundary
    assert (start, end) == (utc(2026, 2, 10, 9, 30), utc(2026, 3, 10, 9, 30))
    start, end = monthly_period_containing(anchor, utc(2026, 2, 10, 9, 29, 59))  # one second before
    assert (start, end) == (utc(2026, 1, 10, 9, 30), utc(2026, 2, 10, 9, 30))


# ---- free tenants ----------------------------------------------------------

def test_free_quota_resets_at_the_anchor_boundary(client, db_session, clock):
    t, auth = make_tenant(db_session, anchor=utc(2026, 1, 20))
    clock.now = utc(2026, 3, 19, 23, 59, 59)           # last second of the Feb 20 - Mar 20 period
    add_usage(db_session, t.id, 1000, at=clock.now)
    h = {**auth, "Idempotency-Key": "late"}
    assert client.post("/generate", json={}, headers=h).status_code == 429

    clock.now = utc(2026, 3, 20)                        # new period begins
    usage = client.get("/usage", headers=auth).json()
    assert usage["api_calls"]["used"] == 0
    assert usage["period"]["start"].startswith("2026-03-20")
    h2 = {**auth, "Idempotency-Key": "fresh"}
    assert client.post("/generate", json={}, headers=h2).status_code == 200


def test_retry_after_points_at_period_end(client, db_session, clock):
    t, auth = make_tenant(db_session, anchor=utc(2026, 1, 1))
    clock.now = utc(2026, 3, 31, 23, 0)
    add_usage(db_session, t.id, 1000, at=clock.now)
    r = client.post("/generate", json={}, headers={**auth, "Idempotency-Key": "x"})
    assert r.headers["Retry-After"] == str(3600)       # one hour until Apr 1


# ---- paid tenants follow Stripe's period ------------------------------------

def upgrade(client, db_session, provider, t, start, end):
    t.stripe_customer_id = "cus_p"
    db_session.commit()
    provider.subscriptions["sub_p"] = stripe_subscription("sub_p", "cus_p", start=start, end=end)
    event = {"id": "evt_up", "type": "checkout.session.completed",
             "created": int(start.timestamp()),
             "data": {"object": {"id": "cs", "mode": "subscription", "payment_status": "paid",
                                 "subscription": "sub_p", "metadata": {"tenant_id": t.id}}}}
    assert post_event(client, event).json()["status"] == "applied"


def test_pro_period_comes_from_stripe(client, db_session, provider, clock):
    t, auth = make_tenant(db_session, anchor=utc(2026, 1, 1))
    clock.now = utc(2026, 3, 15, 12)
    upgrade(client, db_session, provider, t, utc(2026, 3, 15, 11), utc(2026, 4, 15, 11))
    period = client.get("/usage", headers=auth).json()["period"]
    assert period == {"start": "2026-03-15T11:00:00+00:00", "end": "2026-04-15T11:00:00+00:00",
                      "source": "stripe"}


def test_free_usage_does_not_count_against_new_pro_period(client, db_session, provider, clock):
    t, auth = make_tenant(db_session, anchor=utc(2026, 3, 1))
    add_usage(db_session, t.id, 900, at=utc(2026, 3, 10))  # used on Free before upgrading
    clock.now = utc(2026, 3, 15, 12)
    upgrade(client, db_session, provider, t, utc(2026, 3, 15, 11), utc(2026, 4, 15, 11))
    assert client.get("/usage", headers=auth).json()["api_calls"]["used"] == 0


def test_renewal_webhook_moves_the_period(client, db_session, provider, clock):
    t, auth = make_tenant(db_session)
    clock.now = utc(2026, 3, 15, 12)
    upgrade(client, db_session, provider, t, utc(2026, 3, 15, 11), utc(2026, 4, 15, 11))
    add_usage(db_session, t.id, 40_000, at=utc(2026, 4, 1))

    renewed = stripe_subscription("sub_p", "cus_p", start=utc(2026, 4, 15, 11), end=utc(2026, 5, 15, 11))
    post_event(client, {"id": "evt_renew", "type": "customer.subscription.updated",
                        "created": int(utc(2026, 4, 15, 11).timestamp()),
                        "data": {"object": renewed}})
    clock.now = utc(2026, 4, 15, 11, 0, 1)
    usage = client.get("/usage", headers=auth).json()
    assert usage["period"]["start"] == "2026-04-15T11:00:00+00:00"
    assert usage["api_calls"]["used"] == 0


def test_late_renewal_webhook_uses_provisional_period(client, db_session, provider, clock):
    t, auth = make_tenant(db_session)
    clock.now = utc(2026, 3, 15, 12)
    upgrade(client, db_session, provider, t, utc(2026, 3, 15, 11), utc(2026, 4, 15, 11))
    clock.now = utc(2026, 4, 16)                       # past period end, no renewal webhook yet
    period = client.get("/usage", headers=auth).json()["period"]
    assert period["source"] == "stripe_provisional"
    assert period["start"] == "2026-04-15T11:00:00+00:00"


def test_downgrade_starts_a_fresh_free_period(client, db_session, provider, clock):
    t, auth = make_tenant(db_session)
    clock.now = utc(2026, 3, 15, 12)
    upgrade(client, db_session, provider, t, utc(2026, 3, 15, 11), utc(2026, 4, 15, 11))
    add_usage(db_session, t.id, 5_000, at=utc(2026, 3, 20))
    ended = utc(2026, 3, 25)
    canceled = stripe_subscription("sub_p", "cus_p", status="canceled")
    canceled["ended_at"] = int(ended.timestamp())
    post_event(client, {"id": "evt_end", "type": "customer.subscription.deleted",
                        "created": int(ended.timestamp()), "data": {"object": canceled}})
    clock.now = ended + timedelta(hours=1)
    usage = client.get("/usage", headers=auth).json()
    assert usage["plan"] == "free"
    assert usage["period"]["start"].startswith("2026-03-25")
    assert usage["api_calls"]["used"] == 0  # the 5,000 Pro calls don't lock them out
