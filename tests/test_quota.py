from tests.conftest import add_usage


def call(client, auth, key, body=None):
    return client.post("/generate", json=body or {}, headers={**auth, "Idempotency-Key": key})


def test_just_under_limit_allowed(client, db_session, tenant):
    t, auth = tenant
    add_usage(db_session, t.id, 998)
    assert call(client, auth, "k999").status_code == 200


def test_request_landing_exactly_on_limit_allowed_next_rejected(client, db_session, tenant):
    t, auth = tenant
    add_usage(db_session, t.id, 999)
    assert call(client, auth, "k1000").status_code == 200   # 1000/1000: allowed
    blocked = call(client, auth, "k1001")                    # would be 1001: rejected
    assert blocked.status_code == 429
    err = blocked.json()["error"]
    assert err["code"] == "quota_exceeded"
    assert (err["used"], err["limit"], err["requested"]) == (1000, 1000, 1)
    assert int(blocked.headers["Retry-After"]) > 0


def test_token_request_that_would_cross_limit_rejected_whole(client, db_session, tenant):
    t, auth = tenant
    add_usage(db_session, t.id, 99_990, usage_type="tokens")
    r = call(client, auth, "big", {"tokens": {"input_tokens": 6, "output_tokens": 5}})  # 11 tokens
    assert r.status_code == 429
    ok = call(client, auth, "fits", {"tokens": {"input_tokens": 5, "output_tokens": 5}})  # 10
    assert ok.status_code == 200


def test_rejected_request_records_nothing(client, db_session, tenant):
    t, auth = tenant
    add_usage(db_session, t.id, 1000)
    call(client, auth, "over")
    assert client.get("/usage", headers=auth).json()["api_calls"]["used"] == 1000


def test_past_due_gets_402(client, db_session, tenant):
    t, auth = tenant
    t.status = "past_due"
    db_session.commit()
    r = call(client, auth, "k")
    assert r.status_code == 402
    assert r.json()["error"]["code"] == "payment_required"
