"""Which billing period is a tenant in right now?

Pro tenants: the period Stripe reports on their subscription item.
Free tenants: monthly windows anchored on free_period_anchor (sign-up,
or the moment a paid subscription ended).
Periods are half-open: start <= t < end.
"""
import calendar
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import as_utc
from app.models import Subscription, Tenant

LIVE_STATUSES = ("active", "trialing", "past_due", "unpaid", "incomplete")


@dataclass(frozen=True)
class BillingPeriod:
    start: datetime
    end: datetime
    source: str  # "stripe" | "stripe_provisional" | "free"


def add_months(anchor: datetime, months: int) -> datetime:
    """Same day-of-month `months` later, clamped to the month's last day.
    Always computed from the ORIGINAL anchor, so Jan 31 -> Feb 28 -> Mar 31."""
    total = anchor.month - 1 + months
    year, month = anchor.year + total // 12, total % 12 + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return anchor.replace(year=year, month=month, day=day)


def monthly_period_containing(anchor: datetime, now: datetime) -> tuple[datetime, datetime]:
    if now < anchor:
        now = anchor
    n = (now.year - anchor.year) * 12 + (now.month - anchor.month)
    start = add_months(anchor, n)
    if start > now:
        n -= 1
        start = add_months(anchor, n)
    return start, add_months(anchor, n + 1)


def live_subscription(db: Session, tenant_id: str) -> Subscription | None:
    return db.scalars(
        select(Subscription)
        .where(Subscription.tenant_id == tenant_id, Subscription.status.in_(LIVE_STATUSES))
        .order_by(Subscription.current_period_end.desc())
    ).first()


def current_period(db: Session, tenant: Tenant, now: datetime) -> BillingPeriod:
    if tenant.plan != "free":
        sub = live_subscription(db, tenant.id)
        if sub and sub.current_period_start and sub.current_period_end:
            start, end = as_utc(sub.current_period_start), as_utc(sub.current_period_end)
            if start <= now < end:
                return BillingPeriod(start, end, "stripe")
            # Stripe's renewal webhook hasn't reached us yet. Assume the
            # subscription renewed monthly; reconciliation corrects it later.
            start, end = monthly_period_containing(start, now)
            return BillingPeriod(start, end, "stripe_provisional")
    start, end = monthly_period_containing(as_utc(tenant.free_period_anchor), now)
    return BillingPeriod(start, end, "free")
