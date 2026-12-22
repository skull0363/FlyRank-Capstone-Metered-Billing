import logging
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.auth import get_current_tenant
from app.billing_provider import InvalidWebhook, PaymentProvider, get_provider
from app.clock import get_now
from app.config import settings
from app.db import get_db
from app.errors import BillingError
from app.meter_service import build_meter_request, record_usage
from app.models import Plan, Tenant
from app.periods import current_period
from app.pricing import PRICING_VERSION, TokenUsage, format_usd
from app.quota_service import cost_in_period, limit_for, usage_in_period
from app.schemas import GenerateRequest
from app.webhook_service import process_event

logging.basicConfig(level=settings.log_level,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("app")

app = FastAPI(title="Usage Metering & Billing Engine")

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255,
                                       pattern=r"^[A-Za-z0-9_\-:.]+$")]
CurrentTenant = Annotated[Tenant, Depends(get_current_tenant)]
Db = Annotated[Session, Depends(get_db)]
Now = Annotated[datetime, Depends(get_now)]
Provider = Annotated[PaymentProvider, Depends(get_provider)]


@app.exception_handler(BillingError)
def billing_error_handler(request: Request, exc: BillingError):
    return JSONResponse(exc.to_body(), status_code=exc.status_code, headers=exc.headers)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/generate")
def generate(body: GenerateRequest, response: Response, idempotency_key: IdempotencyKey,
             tenant: CurrentTenant, db: Db, now: Now):
    tokens = TokenUsage(**body.tokens.model_dump()) if body.tokens else None
    req = build_meter_request(body.model_dump(), tokens)
    result = record_usage(db, tenant.id, req, idempotency_key, now)
    if result.replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return result.response


@app.get("/usage")
def get_usage(tenant: CurrentTenant, db: Db, now: Now):
    plan = db.get(Plan, tenant.plan)
    period = current_period(db, tenant, now)
    usage = {}
    for usage_type, label in (("api_call", "api_calls"), ("tokens", "tokens")):
        used, limit = usage_in_period(db, tenant.id, usage_type, period), limit_for(plan, usage_type)
        usage[label] = {"used": used, "limit": limit, "remaining": max(0, limit - used)}
    cost = cost_in_period(db, tenant.id, period)
    return {
        "tenant_id": tenant.id,
        "plan": tenant.plan,
        "status": tenant.status,
        "period": {"start": period.start.isoformat(), "end": period.end.isoformat(),
                   "source": period.source},
        **usage,
        "cost": {"pico_usd": cost, "display": format_usd(cost),
                 "pricing_version": PRICING_VERSION},
    }


@app.post("/billing/checkout")
def create_checkout(tenant: CurrentTenant, db: Db, provider: Provider):
    if tenant.plan != "free":
        raise HTTPException(409, f"Tenant is already on the {tenant.plan} plan")
    if not tenant.stripe_customer_id:
        tenant.stripe_customer_id = provider.create_customer(tenant.id, tenant.name)
        db.commit()
    pro = db.get(Plan, "pro")
    url = provider.create_checkout_session(
        tenant.stripe_customer_id, pro.stripe_price_id, tenant.id,
        success_url=f"{settings.public_base_url}/billing/success",
        cancel_url=f"{settings.public_base_url}/billing/cancel")
    return {"checkout_url": url}


@app.get("/billing/success")
def checkout_success():
    return {"message": "Payment received. Your plan updates as soon as Stripe confirms it."}


@app.get("/billing/cancel")
def checkout_cancel():
    return {"message": "Checkout cancelled. You are still on your current plan."}


async def raw_body(request: Request) -> bytes:
    return await request.body()


@app.post("/webhooks/stripe")
def stripe_webhook(payload: Annotated[bytes, Depends(raw_body)], db: Db, provider: Provider,
                   stripe_signature: Annotated[str | None, Header()] = None):
    try:
        event = provider.verify_webhook(payload, stripe_signature)
    except InvalidWebhook:
        log.warning("rejected webhook with invalid signature")
        raise HTTPException(400, "Invalid signature")
    outcome = process_event(db, provider, event)
    log.info("webhook %s (%s): %s", event["id"], event["type"], outcome)
    return {"status": outcome}
