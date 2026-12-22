"""Idempotent demo seed: safe to run any number of times."""
from sqlalchemy import delete

from app.auth import issue_api_key
from app.clock import utcnow
from app.config import settings
from app.db import SessionLocal
from app.models import ApiKey, Plan, Subscription, Tenant, UsageEvent

DEMO_TENANT_ID = "00000000-0000-0000-0000-00000000demo"

PLANS = [
    {"name": "free", "api_call_limit": 1_000, "token_limit": 100_000, "stripe_price_id": None},
    {"name": "pro", "api_call_limit": 50_000, "token_limit": 5_000_000,
     "stripe_price_id": settings.stripe_price_id_pro or None},
]


def upsert_plans(db):
    for spec in PLANS:
        plan = db.get(Plan, spec["name"]) or Plan(name=spec["name"])
        for field, value in spec.items():
            setattr(plan, field, value)
        db.add(plan)


def seed() -> None:
    now = utcnow()
    with SessionLocal() as db:
        upsert_plans(db)
        db.flush()
        for model in (UsageEvent, ApiKey, Subscription):
            db.execute(delete(model).where(model.tenant_id == DEMO_TENANT_ID))
        tenant = db.get(Tenant, DEMO_TENANT_ID) or Tenant(id=DEMO_TENANT_ID)
        tenant.name, tenant.plan, tenant.status = "Acme Corp (demo)", "free", "active"
        tenant.free_period_anchor = now
        db.add(tenant)
        db.flush()
        for i in range(999):
            db.add(UsageEvent(
                tenant_id=DEMO_TENANT_ID, usage_type="api_call", quantity=1,
                cost_pico_usd=100_000_000, pricing_version="seed",
                idempotency_key=f"seed-{i}", request_hash="seed",
                response_snapshot={}, created_at=now))
        api_key = issue_api_key(db, DEMO_TENANT_ID)
        db.commit()
    print(f"Tenant:  {DEMO_TENANT_ID} (999/1000 API calls used)")
    print(f"API key: {api_key}   <- shown once, copy it now")


if __name__ == "__main__":
    seed()
