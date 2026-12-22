import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.billing_provider import PaymentProvider
from app.models import ProcessedWebhookEvent, Tenant
from app.subscription_sync import apply_subscription

log = logging.getLogger(__name__)


def _on_checkout_completed(db: Session, provider: PaymentProvider, event: dict) -> str:
    session = event["data"]["object"]
    if session.get("mode") != "subscription":
        return "ignored_not_subscription"
    tenant_id = (session.get("metadata") or {}).get("tenant_id")
    tenant = db.get(Tenant, tenant_id) if tenant_id else None
    if tenant is None:
        log.warning("checkout %s has no known tenant_id; ignoring", session.get("id"))
        return "ignored_unknown_tenant"
    if session.get("payment_status") not in ("paid", "no_payment_required"):
        return "ignored_unpaid"
    # Fetch the subscription so we store Stripe's CURRENT view of it.
    sub = provider.retrieve_subscription(session["subscription"])
    return apply_subscription(db, tenant, sub, event["created"])


def _on_subscription_changed(db: Session, provider: PaymentProvider, event: dict) -> str:
    sub = event["data"]["object"]
    tenant = db.scalar(select(Tenant).where(Tenant.stripe_customer_id == sub["customer"]))
    if tenant is None:
        log.warning("subscription %s belongs to unknown customer; ignoring", sub["id"])
        return "ignored_unknown_customer"
    return apply_subscription(db, tenant, sub, event["created"])


HANDLERS = {
    "checkout.session.completed": _on_checkout_completed,
    "customer.subscription.created": _on_subscription_changed,
    "customer.subscription.updated": _on_subscription_changed,
    "customer.subscription.deleted": _on_subscription_changed,
}


def process_event(db: Session, provider: PaymentProvider, event: dict) -> str:
    """Exactly-once processing. The 'already seen' record and the state change
    commit together, or not at all."""
    # Fast path: the common replay case.
    if db.get(ProcessedWebhookEvent, event["id"]) is not None:
        return "already_processed"

    # Claim the event id. If two deliveries race, the primary key lets only one win.
    claim = ProcessedWebhookEvent(stripe_event_id=event["id"], event_type=event["type"])
    db.add(claim)
    try:
        db.flush()  # INSERT now; a duplicate id fails here (or waits, then fails)
    except IntegrityError:
        db.rollback()
        return "already_processed"

    handler = HANDLERS.get(event["type"])
    claim.outcome = handler(db, provider, event) if handler else "ignored_unhandled_type"
    db.commit()
    return claim.outcome
