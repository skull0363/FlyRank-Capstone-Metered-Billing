With pico-USD per token (3.1), each event's cost is exact, with nothing to round. Store exact values, sum exact values, and round once, at the very end (when you invoice or display), using a documented rule (round half up to whole cents).

Each tenant gets an API key, a long random secret. The client sends it as Authorization: Bearer <key>. The server looks the key up and derives the tenant from it. Every tenant-scoped query then uses that derived tenant, so no request parameter can ever point at another tenant's data.

1. Store only a hash of the key (SHA-256)

