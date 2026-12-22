"""Proves the quota boundary and idempotency hold under REAL concurrency.

Needs PostgreSQL: SQLite has no row-level locks, so it can't show the race.
Run with:  TEST_DATABASE_URL=postgresql+psycopg://billing:billing@localhost:5432/billing_test pytest -m postgres
"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from app.errors import BillingError
from app.meter_service import build_meter_request, record_usage
from app.models import Base, Plan, Tenant, UsageEvent

PG_URL = os.getenv("TEST_DATABASE_URL", "")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="set TEST_DATABASE_URL to a Postgres URL"),
    pytest.mark.timeout(60),  # a deadlock should fail the test, not hang CI forever
]

NOW = datetime(2026, 3, 15, 12, tzinfo=timezone.utc)
WORKERS = 50


@pytest.fixture(scope="module")
def pg_engine():
    engine = create_engine(PG_URL, pool_size=WORKERS + 5, max_overflow=0)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture()
def Session(pg_engine):
    with pg_engine.begin() as conn:
        conn.execute(text("TRUNCATE usage_events, api_keys, subscriptions, tenants, plans CASCADE"))
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    with factory() as s:
        s.add(Plan(name="free", api_call_limit=1_000, token_limit=100_000))
        s.commit()
    return factory


def make_tenant_with_usage(Session, used: int) -> str:
    with Session() as s:
        t = Tenant(name="Race Corp", plan="free", status="active",
                   free_period_anchor=datetime(2026, 3, 1, tzinfo=timezone.utc))
        s.add(t)
        s.flush()
        s.add_all(UsageEvent(
            tenant_id=t.id, usage_type="api_call", quantity=1, cost_pico_usd=0,
            pricing_version="test", idempotency_key=f"seed-{i}", request_hash="seed",
            response_snapshot={}, created_at=NOW) for i in range(used))
        s.commit()
        return t.id


def run_concurrently(Session, tenant_id: str, keys: list[str]) -> list[str]:
    """Every thread waits at the barrier, then all call record_usage at once."""
    barrier = threading.Barrier(len(keys))
    req = build_meter_request({}, None)  # a plain API call

    def worker(key: str) -> str:
        with Session() as db:
            barrier.wait()
            try:
                result = record_usage(db, tenant_id, req, key, NOW)
                return "replayed" if result.replayed else "ok"
            except BillingError as e:
                return str(e.status_code)

    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        return list(pool.map(worker, keys))


def total_used(Session, tenant_id: str) -> int:
    with Session() as s:
        return s.scalar(select(func.sum(UsageEvent.quantity)).where(
            UsageEvent.tenant_id == tenant_id, UsageEvent.usage_type == "api_call"))


def test_concurrent_requests_never_overshoot_the_quota(Session):
    tenant_id = make_tenant_with_usage(Session, used=990)  # 10 calls left

    outcomes = run_concurrently(Session, tenant_id, [f"k-{i}" for i in range(WORKERS)])

    assert outcomes.count("ok") == 10
    assert outcomes.count("429") == WORKERS - 10
    assert total_used(Session, tenant_id) == 1_000  # exactly the limit, never 1,001+


def test_concurrent_retries_of_one_request_record_one_event(Session):
    tenant_id = make_tenant_with_usage(Session, used=0)

    outcomes = run_concurrently(Session, tenant_id, ["same-key"] * WORKERS)

    assert outcomes.count("ok") == 1
    assert outcomes.count("replayed") == WORKERS - 1
    assert total_used(Session, tenant_id) == 1


def test_different_tenants_do_not_block_each_other(Session):
    a = make_tenant_with_usage(Session, used=995)
    b = make_tenant_with_usage(Session, used=995)
    barrier = threading.Barrier(20)
    req = build_meter_request({}, None)

    def worker(i: int) -> tuple[str, str]:
        tenant_id = a if i % 2 else b
        with Session() as db:
            barrier.wait()
            try:
                record_usage(db, tenant_id, req, f"k-{i}", NOW)
                return tenant_id, "ok"
            except BillingError:
                return tenant_id, "429"

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(worker, range(20)))
    assert sum(1 for t, r in results if t == a and r == "ok") == 5
    assert sum(1 for t, r in results if t == b and r == "ok") == 5
