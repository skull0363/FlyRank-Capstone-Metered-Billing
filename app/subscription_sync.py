"""Turns a Stripe subscription (a dict) into our tenant's plan + status.
Used by both the webhook handler and the reconciliation job."""
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Plan, Subscription, Tenant

log = logging.getLogger(__name__)

ACCESS_OK = {"active", "trialing"}
PAYMENT_PROBLEM = {"past_due", "unpaid", "incomplete"}
# anything else (canceled, incomplete_expired, paused) means "no paid plan"


def _ts(value: int | None) -> datetime | None:
    return datetime.fromtimestamp(value, tz=timezone.utc) if value else None


def _period(sub: dict) -> tuple[datetime | None, datetime | None]:
    """Since API version 2025-03-31.basil the period lives on the subscription
    ITEM, not the subscription. Fall back to the old location just in case."""
    items = (sub.get("items") or {}).get("data") or []
    source = items[0] if items else sub
    return _ts(source.get("current_period_start")), _ts(source.get("current_period_end"))


def _price_id(sub: dict) -> str | None:
    items = (sub.get("items") or {}).get("data") or []
    return items[0]["price"]["id"] if items else None


def apply_subscription(db: Session, tenant: Tenant, sub: dict, event_created: int) -> str:
    """Upserts our mirror of `sub` and recomputes the tenant's access. Does not commit."""
    row = db.get(Subscription, sub["id"])
    if row and row.last_event_created and event_created < row.last_event_created:
        return "ignored_stale"  # an older event arrived after a newer one

    if row is None:
        row = Subscription(id=sub["id"], tenant_id=tenant.id)
        db.add(row)
    row.status = sub["status"]
    row.price_id = _price_id(sub)
    row.current_period_start, row.current_period_end = _period(sub)
    row.last_event_created = event_created

    was_paid = tenant.plan != "free"
    if row.status in ACCESS_OK or row.status in PAYMENT_PROBLEM:
        plan = db.scalar(select(Plan.name).where(Plan.stripe_price_id == row.price_id))
        if plan is None:
            # A config error we want loud: raising makes Stripe retry later.
            raise ValueError(f"No plan is mapped to Stripe price {row.price_id!r}")
        tenant.plan = plan
        tenant.status = "active" if row.status in ACCESS_OK else "past_due"
    else:
        tenant.plan = "free"
        tenant.status = "active"  # downgraded, NOT locked out
        if was_paid:
            # A fresh free period starts when the paid one ends.
            tenant.free_period_anchor = _ts(sub.get("ended_at")) or _ts(event_created)
    log.info("tenant %s -> plan=%s status=%s (stripe status %s)",
             tenant.id, tenant.plan, tenant.status, row.status)
    return "applied"
