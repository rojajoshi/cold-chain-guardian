import pytest

from telstra import loss_of_connectivity as loc
from telstra.client import TelstraError


def sandbox_create(msisdns, destination):
    """What the sandbox returns: 201 if every number works, 207 with errors otherwise."""
    subs, errors = [], []
    for m in msisdns:
        if m.endswith("403"):
            errors.append({"type": "AUTHORIZATION_ERROR", "status": 403, "msisdn": m,
                           "message-content": f"You do not have access to this device - {m}"})
        elif m.endswith("409"):
            errors.append({"type": "SUBSCRIPTION_EXISTS", "status": 409, "msisdn": m,
                           "message-content": f"A subscription already exists for this device - {m}"})
        else:
            subs.append({"subscriptionId": f"00000000-0000-4000-8000-0{m}", "msisdn": m,
                         "status": 201, "notificationDestination": destination})
    resp = {"status": 207 if errors else 201,
            "message": "partial_success" if errors else "successful", "subscriptions": subs}
    if errors:
        resp["errors"] = errors
    return resp


@pytest.fixture
def fake_call(monkeypatch):
    calls = []

    def call(method, path, params=None, body=None):
        calls.append((method, path, body))
        if method == "POST":
            entry = body["subscriptions"][0]
            return sandbox_create(entry["msisdn"], entry["notificationDestination"])
        return {"ok": True}

    monkeypatch.setattr(loc, "call", call)
    return calls


def test_create_sends_the_confirmed_body(fake_call):
    loc.create_subscriptions(["61412345604", "61412345607"], "https://hook.example/loc")
    method, path, body = fake_call[0]
    assert (method, path) == ("POST", "/loss-of-connectivity/v0/subscriptions")
    assert body == {
        "monitoringType": "LOSS_OF_CONNECTIVITY",
        "subscriptions": [{"msisdn": ["61412345604", "61412345607"],
                           "notificationDestination": "https://hook.example/loc"}],
    }


def test_create_needs_a_number():
    with pytest.raises(ValueError):
        loc.create_subscriptions([])


def test_get_and_delete_use_the_id_in_the_path(fake_call):
    loc.get_subscription("abc")
    loc.delete_subscription("abc")
    assert fake_call == [("GET", "/loss-of-connectivity/v0/subscriptions/abc", None),
                         ("DELETE", "/loss-of-connectivity/v0/subscriptions/abc", None)]


def test_whole_fleet_in_one_request(fake_call):
    trucks = [{"tracker_msisdn": "61412345604"}, {"tracker_msisdn": "61412345607"}]
    results = loc.subscribe_fleet(trucks)
    assert len(fake_call) == 1
    assert results["61412345604"] == {"ok": True,
                                      "subscription_id": "00000000-0000-4000-8000-061412345604"}


def test_partial_success_reports_each_number(fake_call):
    trucks = [{"tracker_msisdn": m} for m in ("61412345604", "61400000403", "61400000409")]
    results = loc.subscribe_fleet(trucks)
    assert results["61412345604"]["ok"] is True
    assert results["61400000403"]["ok"] is False
    assert "AUTHORIZATION_ERROR" in results["61400000403"]["error"]
    assert results["61400000409"] == {"ok": True, "subscription_id": None, "note": "already subscribed"}


def test_all_failed_is_207_with_empty_list():
    resp = sandbox_create(["61400000403"], "x")
    assert resp["subscriptions"] == []
    assert loc.results_by_msisdn(resp)["61400000403"]["ok"] is False


def test_whole_request_errors_are_raised(monkeypatch):
    def call(*a, **k):
        raise TelstraError(503, "unavailable")
    monkeypatch.setattr(loc, "call", call)
    with pytest.raises(TelstraError):
        loc.subscribe_fleet([{"tracker_msisdn": "61412345604"}])
