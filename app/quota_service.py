import math
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import BillingError
from app.models import Plan, Tenant, UsageEvent
from app.periods import BillingPeriod

LIMIT_COLUMN = {"api_call": "api_call_limit", "tokens": "token_limit"}


def _in_period(tenant_id: str, period: BillingPeriod):
    return (UsageEvent.tenant_id == tenant_id,
            UsageEvent.created_at >= period.start,
            UsageEvent.created_at < period.end)


def usage_in_period(db: Session, tenant_id: str, usage_type: str, period: BillingPeriod) -> int:
    stmt = select(func.coalesce(func.sum(UsageEvent.quantity), 0)).where(
        *_in_period(tenant_id, period), UsageEvent.usage_type == usage_type)
    return int(db.scalar(stmt))


def cost_in_period(db: Session, tenant_id: str, period: BillingPeriod) -> int:
    stmt = select(func.coalesce(func.sum(UsageEvent.cost_pico_usd), 0)).where(
        *_in_period(tenant_id, period))
    return int(db.scalar(stmt))


def limit_for(plan: Plan, usage_type: str) -> int:
    return getattr(plan, LIMIT_COLUMN[usage_type])


def check_quota(db: Session, tenant: Tenant, period: BillingPeriod,
                usage_type: str, requested: int, now: datetime) -> None:
    """Raises BillingError if the request must be refused.
    Rule: allowed iff used + requested <= limit (landing exactly on the limit is allowed)."""
    if tenant.status == "past_due":
        raise BillingError(
            402, "payment_required",
            "Your last payment failed. Update your payment method to keep using the API.",
            details={"upgrade_url": "/billing/checkout"})

    plan = db.get(Plan, tenant.plan)
    limit = limit_for(plan, usage_type)
    used = usage_in_period(db, tenant.id, usage_type, period)
    if used + requested > limit:
        retry_after = max(1, math.ceil((period.end - now).total_seconds()))
        details = {"usage_type": usage_type, "used": used, "limit": limit,
                   "requested": requested, "resets_at": period.end.isoformat()}
        if tenant.plan == "free":
            details["upgrade_url"] = "/billing/checkout"
        raise BillingError(
            429, "quota_exceeded",
            f"{usage_type} quota exceeded: {used}/{limit} used this period and this request "
            f"needs {requested}. The quota resets at {period.end.isoformat()}.",
            details=details, headers={"Retry-After": str(retry_after)})
