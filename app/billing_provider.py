"""Everything that talks to Stripe lives behind this interface, so business
logic never imports `stripe` and tests can swap in a fake."""
import json
from typing import Protocol

import stripe

from app.config import settings


class InvalidWebhook(Exception):
    pass


class PaymentProvider(Protocol):
    def create_customer(self, tenant_id: str, name: str) -> str: ...
    def create_checkout_session(self, customer_id: str, price_id: str, tenant_id: str,
                                success_url: str, cancel_url: str) -> str: ...
    def retrieve_subscription(self, subscription_id: str) -> dict: ...
    def list_subscriptions(self, customer_id: str) -> list[dict]: ...
    def verify_webhook(self, payload: bytes, signature: str | None) -> dict: ...


def verify_stripe_signature(payload: bytes, signature: str | None, secret: str) -> dict:
    """Checks the HMAC and the timestamp (default 5-minute tolerance against replays),
    then returns the event as a plain dict."""
    try:
        stripe.WebhookSignature.verify_header(
            payload.decode("utf-8"), signature, secret,
            tolerance=stripe.Webhook.DEFAULT_TOLERANCE)
        return json.loads(payload)
    except (stripe.SignatureVerificationError, ValueError, UnicodeDecodeError) as exc:
        raise InvalidWebhook(str(exc)) from exc


class StripeProvider:
    def __init__(self, api_key: str, webhook_secret: str):
        self._client = stripe.StripeClient(api_key)
        self._webhook_secret = webhook_secret

    def create_customer(self, tenant_id: str, name: str) -> str:
        customer = self._client.v1.customers.create(
            params={"name": name, "metadata": {"tenant_id": tenant_id}},
            # Stripe-side idempotency: a double-click can't create two customers.
            options={"idempotency_key": f"create-customer-{tenant_id}"})
        return customer.id

    def create_checkout_session(self, customer_id, price_id, tenant_id, success_url, cancel_url) -> str:
        session = self._client.v1.checkout.sessions.create(params={
            "mode": "subscription",
            "customer": customer_id,
            "line_items": [{"price": price_id, "quantity": 1}],
            "success_url": success_url,
            "cancel_url": cancel_url,
            "client_reference_id": tenant_id,
            "metadata": {"tenant_id": tenant_id},
            "subscription_data": {"metadata": {"tenant_id": tenant_id}},
        })
        return session.url

    def retrieve_subscription(self, subscription_id: str) -> dict:
        return self._client.v1.subscriptions.retrieve(subscription_id).to_dict()

    def list_subscriptions(self, customer_id: str) -> list[dict]:
        page = self._client.v1.subscriptions.list(
            params={"customer": customer_id, "status": "all", "limit": 10})
        return [s.to_dict() for s in page.data]

    def verify_webhook(self, payload: bytes, signature: str | None) -> dict:
        return verify_stripe_signature(payload, signature, self._webhook_secret)


def get_provider() -> PaymentProvider:
    return StripeProvider(settings.stripe_secret_key.get_secret_value(),
                          settings.stripe_webhook_secret.get_secret_value())
