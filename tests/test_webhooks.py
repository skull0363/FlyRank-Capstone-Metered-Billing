import json

from app.models import Subscription, Tenant
from tests.conftest import (PRO_PRICE_ID, post_event, sign, stripe_subscription)


def checkout_event(tenant_id, event_id="evt_checkout_1", sub_id="sub_1", created=1_770_000_100):
    return {"id": event_id, "type": "checkout.session.completed", "created": created,
            "data": {"object": {"id": "cs_1", "mode": "subscription", "payment_status": "paid",
                                "subscription": sub_id, "metadata": {"tenant_id": tenant_id}}}}


def sub_event(event_type, sub, event_id, created):
    return {"id": event_id, "type": event_type, "created": created, "data": {"object": sub}}


def setup_customer(db_session, tenant, provider, sub_id="sub_1", **sub_kwargs):
    t, _ = tenant
    t.stripe_customer_id = "cus_1"
    db_session.commit()
    provider.subscriptions[sub_id] = stripe_subscription(sub_id, "cus_1", **sub_kwargs)
    return t


def test_forged_signature_rejected_and_nothing_changes(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    payload = json.dumps(checkout_event(t.id)).encode()
    r = client.post("/webhooks/stripe", content=payload,
                    headers={"Stripe-Signature": sign(payload, secret="whsec_attacker")})
    assert r.status_code == 400
    db_session.refresh(t)
    assert t.plan == "free"


def test_missing_signature_rejected(client):
    assert client.post("/webhooks/stripe", content=b"{}").status_code == 400


def test_tampered_payload_rejected(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    payload = json.dumps(checkout_event(t.id)).encode()
    sig = sign(payload)
    tampered = payload.replace(b'"paid"', b'"PAID"')
    assert client.post("/webhooks/stripe", content=tampered,
                       headers={"Stripe-Signature": sig}).status_code == 400


def test_old_signature_rejected(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    payload = json.dumps(checkout_event(t.id)).encode()
    stale = sign(payload, timestamp=1_000_000_000)  # 2001: way outside tolerance
    assert client.post("/webhooks/stripe", content=payload,
                       headers={"Stripe-Signature": stale}).status_code == 400


def test_checkout_upgrades_tenant_and_usage_shows_pro_limits(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    r = post_event(client, checkout_event(t.id))
    assert r.json()["status"] == "applied"
    db_session.refresh(t)
    assert (t.plan, t.status) == ("pro", "active")
    _, auth = tenant
    assert client.get("/usage", headers=auth).json()["api_calls"]["limit"] == 50_000


def test_duplicate_webhook_processed_once(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    event = checkout_event(t.id)
    assert post_event(client, event).json()["status"] == "applied"
    assert post_event(client, event).json()["status"] == "already_processed"


def test_checkout_without_tenant_metadata_is_acknowledged_not_500(client):
    event = {"id": "evt_trigger", "type": "checkout.session.completed", "created": 1,
             "data": {"object": {"id": "cs_x", "mode": "payment", "metadata": {}}}}
    r = post_event(client, event)
    assert r.status_code == 200
    assert r.json()["status"].startswith("ignored")


def test_unknown_price_fails_loudly_and_is_not_marked_processed(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider, price="price_nobody_configured")
    event = checkout_event(t.id)
    try:
        r = post_event(client, event)
        assert r.status_code == 500
    except ValueError:
        pass  # TestClient re-raises server errors by default
    assert db_session.get(Tenant, t.id).plan == "free"
    # Fix the config, Stripe retries the same event -> it is processed now
    provider.subscriptions["sub_1"]["items"]["data"][0]["price"]["id"] = PRO_PRICE_ID
    assert post_event(client, event).json()["status"] == "applied"


def test_cancellation_downgrades_to_free_without_locking_out(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    post_event(client, checkout_event(t.id))
    canceled = stripe_subscription("sub_1", "cus_1", status="canceled")
    canceled["ended_at"] = 1_773_000_000
    post_event(client, sub_event("customer.subscription.deleted", canceled, "evt_del", 1_773_000_000))
    db_session.refresh(t)
    assert (t.plan, t.status) == ("free", "active")
    _, auth = tenant
    assert client.post("/generate", json={}, headers={**auth, "Idempotency-Key": "after"}).status_code == 200


def test_payment_failure_marks_past_due(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    post_event(client, checkout_event(t.id))
    past_due = stripe_subscription("sub_1", "cus_1", status="past_due")
    post_event(client, sub_event("customer.subscription.updated", past_due, "evt_pd", 1_770_000_200))
    db_session.refresh(t)
    assert (t.plan, t.status) == ("pro", "past_due")


def test_out_of_order_stale_event_is_ignored(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    post_event(client, checkout_event(t.id, created=1_770_000_100))
    newer = stripe_subscription("sub_1", "cus_1", status="past_due")
    post_event(client, sub_event("customer.subscription.updated", newer, "evt_new", 1_770_000_300))
    older = stripe_subscription("sub_1", "cus_1", status="active")
    r = post_event(client, sub_event("customer.subscription.updated", older, "evt_old", 1_770_000_200))
    assert r.json()["status"] == "ignored_stale"
    assert db_session.get(Subscription, "sub_1").status == "past_due"


def test_subscription_event_before_checkout_event_is_not_lost(client, db_session, tenant, provider):
    t = setup_customer(db_session, tenant, provider)
    created = stripe_subscription("sub_1", "cus_1")
    r = post_event(client, sub_event("customer.subscription.created", created, "evt_c", 1_770_000_050))
    assert r.json()["status"] == "applied"     # found by customer id, no checkout needed yet
    db_session.refresh(t)
    assert t.plan == "pro"
