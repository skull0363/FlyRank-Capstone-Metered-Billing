from tests.conftest import add_usage, make_tenant


def test_no_api_key_is_401(client):
    assert client.post("/generate", json={}, headers={"Idempotency-Key": "a"}).status_code == 401
    assert client.get("/usage").status_code == 401


def test_wrong_api_key_is_401(client, tenant):
    r = client.get("/usage", headers={"Authorization": "Bearer mb_test_not-a-real-key"})
    assert r.status_code == 401


def test_tenants_only_see_their_own_usage(client, db_session, tenant):
    t1, auth1 = tenant
    t2, auth2 = make_tenant(db_session, name="Other Corp")
    add_usage(db_session, t2.id, 500)
    assert client.get("/usage", headers=auth1).json()["api_calls"]["used"] == 0
    assert client.get("/usage", headers=auth2).json()["api_calls"]["used"] == 500


def test_api_key_is_stored_hashed(db_session, tenant):
    from app.models import ApiKey
    _, auth = tenant
    raw = auth["Authorization"].removeprefix("Bearer ")
    stored = db_session.query(ApiKey).one()
    assert stored.key_hash != raw and raw not in stored.key_hash
