from sqlalchemy import func, select

from app.models import UsageEvent


def count_events(db, tenant_id, key):
    return db.scalar(select(func.count()).select_from(UsageEvent).where(
        UsageEvent.tenant_id == tenant_id, UsageEvent.idempotency_key == key))


def test_same_key_records_exactly_one_event_and_replays_response(client, db_session, tenant):
    t, auth = tenant
    body = {"tokens": {"input_tokens": 1000, "output_tokens": 500}}
    r1 = client.post("/generate", json=body, headers={**auth, "Idempotency-Key": "abc123"})
    r2 = client.post("/generate", json=body, headers={**auth, "Idempotency-Key": "abc123"})

    assert r1.status_code == r2.status_code == 200
    assert r2.json() == r1.json()                       # the retry mirrors the original
    assert r2.headers["Idempotent-Replayed"] == "true"
    assert "Idempotent-Replayed" not in r1.headers
    assert count_events(db_session, t.id, "abc123") == 1


def test_same_key_with_different_body_is_rejected(client, db_session, tenant):
    t, auth = tenant
    h = {**auth, "Idempotency-Key": "k-1"}
    client.post("/generate", json={"tokens": {"input_tokens": 10}}, headers=h)
    r = client.post("/generate", json={"tokens": {"input_tokens": 99999}}, headers=h)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "idempotency_key_reused"
    assert count_events(db_session, t.id, "k-1") == 1


def test_same_key_from_two_tenants_is_two_events(client, db_session, tenant):
    from tests.conftest import make_tenant
    t1, auth1 = tenant
    t2, auth2 = make_tenant(db_session, name="Other Corp")
    client.post("/generate", json={}, headers={**auth1, "Idempotency-Key": "shared"})
    client.post("/generate", json={}, headers={**auth2, "Idempotency-Key": "shared"})
    assert count_events(db_session, t1.id, "shared") == 1
    assert count_events(db_session, t2.id, "shared") == 1


def test_negative_tokens_rejected(client, tenant):
    _, auth = tenant
    r = client.post("/generate", json={"tokens": {"input_tokens": -50000}},
                    headers={**auth, "Idempotency-Key": "neg"})
    assert r.status_code == 422


def test_cached_cannot_exceed_input(client, tenant):
    _, auth = tenant
    r = client.post("/generate", json={"tokens": {"input_tokens": 10, "cached_input_tokens": 11}},
                    headers={**auth, "Idempotency-Key": "c"})
    assert r.status_code == 422


def test_unknown_fields_rejected(client, tenant):
    _, auth = tenant
    r = client.post("/generate", json={"tenant_id": "someone-else"},
                    headers={**auth, "Idempotency-Key": "x"})
    assert r.status_code == 422


def test_missing_idempotency_key_rejected(client, tenant):
    _, auth = tenant
    assert client.post("/generate", json={}, headers=auth).status_code == 422
