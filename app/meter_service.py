import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import BillingError
from app.models import Tenant, UsageEvent, gen_id
from app.periods import current_period
from app.pricing import (PICO_USD_PER_API_CALL, PRICING_VERSION, TokenUsage,
                         billable_token_quantity, token_cost_pico_usd)
from app.quota_service import check_quota


@dataclass(frozen=True)
class MeterRequest:
    usage_type: str
    quantity: int
    cost_pico_usd: int
    tokens: TokenUsage
    request_hash: str


@dataclass(frozen=True)
class MeterResult:
    response: dict
    replayed: bool


def fingerprint(body: dict) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def build_meter_request(body: dict, tokens: TokenUsage | None) -> MeterRequest:
    if tokens is None:
        return MeterRequest("api_call", 1, PICO_USD_PER_API_CALL, TokenUsage(), fingerprint(body))
    return MeterRequest("tokens", billable_token_quantity(tokens),
                        token_cost_pico_usd(tokens), tokens, fingerprint(body))


def _find(db: Session, tenant_id: str, key: str) -> UsageEvent | None:
    return db.scalar(select(UsageEvent).where(
        UsageEvent.tenant_id == tenant_id, UsageEvent.idempotency_key == key))


def _replay(existing: UsageEvent, req: MeterRequest) -> MeterResult:
    if existing.request_hash != req.request_hash:
        raise BillingError(
            422, "idempotency_key_reused",
            "This Idempotency-Key was already used with a different request body. "
            "Use a new key for a new request.")
    return MeterResult(dict(existing.response_snapshot), replayed=True)


def record_usage(db: Session, tenant_id: str, req: MeterRequest,
                 idempotency_key: str, now: datetime) -> MeterResult:
    # 1. Fast path: a retry of something we already recorded.
    existing = _find(db, tenant_id, idempotency_key)
    if existing:
        return _replay(existing, req)

    try:
        # 2. Lock this tenant's row. Every other metering request for the same
        #    tenant now waits here until we commit or roll back.
        tenant = db.execute(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()

        # 3. Re-check under the lock: a concurrent request with the same key
        #    may have committed while we were waiting.
        existing = _find(db, tenant_id, idempotency_key)
        if existing:
            result = _replay(existing, req)
            db.rollback()
            return result

        # 4. Quota check and insert happen inside the same locked transaction.
        period = current_period(db, tenant, now)
        check_quota(db, tenant, period, req.usage_type, req.quantity, now)

        event_id = gen_id()
        response = {
            "usage_event_id": event_id,
            "usage_type": req.usage_type,
            "quantity": req.quantity,
            "cost_pico_usd": req.cost_pico_usd,
            "pricing_version": PRICING_VERSION,
        }
        db.add(UsageEvent(
            id=event_id, tenant_id=tenant_id, usage_type=req.usage_type,
            quantity=req.quantity, cost_pico_usd=req.cost_pico_usd,
            pricing_version=PRICING_VERSION,
            input_tokens=req.tokens.input_tokens,
            cached_input_tokens=req.tokens.cached_input_tokens,
            output_tokens=req.tokens.output_tokens,
            reasoning_tokens=req.tokens.reasoning_tokens,
            idempotency_key=idempotency_key, request_hash=req.request_hash,
            response_snapshot=response, created_at=now,
        ))
        db.commit()
        return MeterResult(response, replayed=False)
    except BillingError:
        db.rollback()  # release the lock before refusing
        raise
    except IntegrityError:
        # Last line of defence: the unique constraint caught a duplicate
        # that slipped past both checks (e.g. on a DB without row locks).
        db.rollback()
        existing = _find(db, tenant_id, idempotency_key)
        if existing is None:
            raise
        return _replay(existing, req)
