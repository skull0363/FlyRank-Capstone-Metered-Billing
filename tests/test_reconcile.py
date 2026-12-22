from app.reconcile import reconcile_once
from tests.conftest import stripe_subscription


def test_reconcile_fixes_a_missed_upgrade(db_session, tenant, provider):
    t, _ = tenant
    t.stripe_customer_id = "cus_r"
    db_session.commit()
    # Stripe says active Pro, but the webhook never reached us.
    provider.subscriptions["sub_r"] = stripe_subscription("sub_r", "cus_r")
    assert reconcile_once(db_session, provider) == [t.id]
    db_session.refresh(t)
    assert t.plan == "pro"
    assert reconcile_once(db_session, provider) == []   # second run: nothing to fix


def test_reconcile_fixes_a_missed_cancellation(db_session, tenant, provider):
    t, _ = tenant
    t.stripe_customer_id = "cus_r"
    db_session.commit()
    provider.subscriptions["sub_r"] = stripe_subscription("sub_r", "cus_r")
    reconcile_once(db_session, provider)
    provider.subscriptions["sub_r"]["status"] = "canceled"
    assert reconcile_once(db_session, provider) == [t.id]
    db_session.refresh(t)
    assert (t.plan, t.status) == ("free", "active")
