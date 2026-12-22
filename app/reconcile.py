"""Background job: compare our subscription mirror with Stripe's truth and fix
drift caused by missed or failed webhooks.

Run once:     python -m app.reconcile --once
Run forever:  python -m app.reconcile        (the `worker` service in docker compose)
"""
import argparse
import logging
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.billing_provider import PaymentProvider, get_provider
from app.clock import utcnow
from app.db import SessionLocal
from app.models import Tenant
from app.periods import live_subscription
from app.subscription_sync import apply_subscription

log = logging.getLogger("reconcile")

LIVE_FIRST = {"active": 0, "trialing": 0, "past_due": 1, "unpaid": 1, "incomplete": 1}


def reconcile_once(db: Session, provider: PaymentProvider) -> list[str]:
    fixed = []
    now_ts = int(utcnow().timestamp())
    tenants = db.scalars(select(Tenant).where(Tenant.stripe_customer_id.is_not(None))).all()
    for tenant in tenants:
        subs = provider.list_subscriptions(tenant.stripe_customer_id)
        if not subs:
            continue
        # Prefer a live subscription; otherwise the most recently created one.
        truth = sorted(subs, key=lambda s: (LIVE_FIRST.get(s["status"], 2), -s["created"]))[0]
        before = (tenant.plan, tenant.status)
        mine = live_subscription(db, tenant.id)
        if mine is None or mine.id != truth["id"] or mine.status != truth["status"]:
            apply_subscription(db, tenant, truth, now_ts)
            if (tenant.plan, tenant.status) != before or mine is None or mine.status != truth["status"]:
                fixed.append(tenant.id)
                log.warning("DRIFT fixed for tenant %s: %s -> %s",
                            tenant.id, before, (tenant.plan, tenant.status))
    db.commit()
    return fixed


def run_forever(interval_seconds: int = 3600, max_attempts: int = 3) -> None:
    provider = get_provider()
    while True:
        for attempt in range(1, max_attempts + 1):
            try:
                with SessionLocal() as db:
                    fixed = reconcile_once(db, provider)
                log.info("reconciliation finished, %d tenant(s) fixed", len(fixed))
                break
            except Exception:
                log.exception("reconciliation attempt %d/%d failed", attempt, max_attempts)
                time.sleep(2 ** attempt)  # 2s, 4s, 8s
        else:
            # Every attempt failed: this is the "failure alert".
            log.critical("ALERT: reconciliation failed %d times in a row", max_attempts)
        time.sleep(interval_seconds)


if __name__ == "__main__":
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=3600)
    args = parser.parse_args()
    if args.once:
        with SessionLocal() as db:
            print(reconcile_once(db, get_provider()))
    else:
        run_forever(args.interval)
