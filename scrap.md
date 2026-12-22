With pico-USD per token (3.1), each event's cost is exact, with nothing to round. Store exact values, sum exact values, and round once, at the very end (when you invoice or display), using a documented rule (round half up to whole cents).

Each tenant gets an API key, a long random secret. The client sends it as Authorization: Bearer <key>. The server looks the key up and derives the tenant from it. Every tenant-scoped query then uses that derived tenant, so no request parameter can ever point at another tenant's data.

1. Store only a hash of the key (SHA-256)

web handler:
1. Check whether the event ID is in processed_webhook_events.
2. Run the handler, which commits on its own.
3. Insert the event ID and commit again.

Race: two deliveries of the same event arriving together both pass step 1 before either reaches step 3, so both process it.
Crash window: if the process dies between steps 2 and 3, the state change is saved but the "processed" record isn't. Stripe retries, and the event gets applied again.

The stripe_event_id primary key does the deduplication. If another transaction already inserted that ID, your INSERT fails with IntegrityError, which means "already processed". 