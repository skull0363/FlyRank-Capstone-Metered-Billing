import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import issue_api_key
from app.billing_provider import get_provider, verify_stripe_signature
from app.clock import get_now
from app.db import get_db
from app.main import app
from app.models import Base, Plan, Tenant, UsageEvent

TEST_WEBHOOK_SECRET = "whsec_test_secret_for_ci_only"
PRO_PRICE_ID = "price_test_pro"
FROZEN_NOW = datetime(2026, 3, 15, 12, 0, tzinfo=timezone.utc)


class FakeProvider:
    """Stands in for Stripe. Real signature checking, fake API calls."""

    def __init__(self):
        self.subscriptions: dict[str, dict] = {}
        self.customers_created = 0

    def create_customer(self, tenant_id, name):
        self.customers_created += 1
        return f"cus_test_{tenant_id[:8]}"

    def create_checkout_session(self, customer_id, price_id, tenant_id, success_url, cancel_url):
        return "https://checkout.stripe.test/session"

    def retrieve_subscription(self, subscription_id):
        return self.subscriptions[subscription_id]

    def list_subscriptions(self, customer_id):
        return [s for s in self.subscriptions.values() if s["customer"] == customer_id]

    def verify_webhook(self, payload, signature):
        return verify_stripe_signature(payload, signature, TEST_WEBHOOK_SECRET)


def seed_plans(session):
    session.add_all([
        Plan(name="free", api_call_limit=1_000, token_limit=100_000),
        Plan(name="pro", api_call_limit=50_000, token_limit=5_000_000,
             stripe_price_id=PRO_PRICE_ID),
    ])
    session.commit()


@pytest.fixture()
def engine():
    # StaticPool = ONE shared connection, so every session sees the same
    # in-memory database (otherwise each connection gets its own empty DB).
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def db_session(engine):
    session = sessionmaker(bind=engine, autoflush=False)()
    seed_plans(session)
    yield session
    session.close()


@pytest.fixture()
def clock():
    """A controllable clock: tests can move time forward with clock.now = ..."""
    class Clock:
        now = FROZEN_NOW
    return Clock()


@pytest.fixture()
def provider():
    return FakeProvider()


@pytest.fixture()
def client(db_session, clock, provider):
    def override_get_db():
        try:
            yield db_session
        finally:
            db_session.rollback()  # mimic get_db(): close() discards uncommitted work

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_now] = lambda: clock.now
    app.dependency_overrides[get_provider] = lambda: provider
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def make_tenant(session, name="Acme Corp", plan="free", anchor=None):
    t = Tenant(name=name, plan=plan, status="active",
               free_period_anchor=anchor or datetime(2026, 1, 1, tzinfo=timezone.utc))
    session.add(t)
    session.flush()
    key = issue_api_key(session, t.id)
    session.commit()
    return t, {"Authorization": f"Bearer {key}"}


def add_usage(session, tenant_id, n, usage_type="api_call", at=FROZEN_NOW):
    for i in range(n):
        session.add(UsageEvent(
            tenant_id=tenant_id, usage_type=usage_type, quantity=1, cost_pico_usd=0,
            pricing_version="test", idempotency_key=f"seed-{usage_type}-{at.isoformat()}-{i}",
            request_hash="seed", response_snapshot={}, created_at=at))
    session.commit()


@pytest.fixture()
def tenant(db_session):
    return make_tenant(db_session)


def sign(payload: bytes, secret: str = TEST_WEBHOOK_SECRET, timestamp: int | None = None) -> str:
    """Stripe's scheme: HMAC-SHA256 over '{timestamp}.{payload}'."""
    timestamp = timestamp or int(time.time())
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


def stripe_subscription(sub_id, customer, status="active", price=PRO_PRICE_ID,
                        start=datetime(2026, 3, 10, tzinfo=timezone.utc),
                        end=datetime(2026, 4, 10, tzinfo=timezone.utc), created=1_770_000_000):
    """Shaped like a basil+ API Subscription: the period lives on the item."""
    return {
        "id": sub_id, "object": "subscription", "customer": customer, "status": status,
        "created": created, "ended_at": None,
        "items": {"data": [{
            "price": {"id": price},
            "current_period_start": int(start.timestamp()),
            "current_period_end": int(end.timestamp()),
        }]},
    }


def post_event(client, event: dict, secret: str = TEST_WEBHOOK_SECRET):
    payload = json.dumps(event).encode()
    return client.post("/webhooks/stripe", content=payload,
                       headers={"Stripe-Signature": sign(payload, secret)})