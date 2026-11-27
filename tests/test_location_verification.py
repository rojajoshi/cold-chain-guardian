import pytest
import requests

from telstra import client
from telstra import location_verification as lv
from telstra.client import TelstraError

SANDBOX = "https://prod.okapi.ogw.evolve.okapi.telstra.com/telstradev/v1/sandbox"


@pytest.fixture
def api(monkeypatch):
    """Make lv.call return or raise whatever .outcome is set to."""
    class Api:
        outcome = {"verificationResult": "TRUE"}
        bodies = []

    def call(method, path, params=None, body=None):
        Api.bodies.append(body)
        if isinstance(Api.outcome, Exception):
            raise Api.outcome
        return Api.outcome

    monkeypatch.setattr(lv, "call", call)
    monkeypatch.setattr(client, "BASE_URL", SANDBOX)
    Api.bodies = []
    return Api


@pytest.mark.parametrize("answer", ["TRUE", "FALSE", "PARTIAL"])
def test_live_answer_is_returned(api, answer):
    api.outcome = {"verificationResult": answer.lower()}
    assert lv.verify("+61412345678", -37.8, 144.9) == answer


def test_unable_to_locate_is_unreachable(api):
    api.outcome = TelstraError(422, {"code": "LOCATION_VERIFICATION.UNABLE_TO_LOCATE"})
    assert lv.verify("+61400004224", -37.8, 144.9) == "UNREACHABLE"


def test_radius_is_raised_to_one_km(api):
    lv.verify("+61412345678", -37.8, 144.9, radius_m=200)
    assert api.bodies[0]["area"]["radius"] == 1000


@pytest.mark.parametrize("phone, expected", [
    ("+61412345678", "TRUE"),
    ("+61400002001", "FALSE"),
    ("+61400002002", "PARTIAL"),
    ("+61400004224", "UNREACHABLE"),
])
def test_expired_token_uses_sandbox_answer(api, caplog, phone, expected):
    api.outcome = TelstraError(401, "expired")
    assert lv.verify(phone, -37.8, 144.9) == expected
    assert "using sandbox answer" in caplog.text


@pytest.mark.parametrize("err", [TelstraError(503, "down"), requests.Timeout("slow"),
                                 requests.ConnectionError("offline")])
def test_unavailable_telstra_uses_sandbox_answer(api, err):
    api.outcome = err
    assert lv.verify("+61400002001", -37.8, 144.9) == "FALSE"


@pytest.mark.parametrize("status", [403, 404, 400])
def test_real_errors_are_not_replaced(api, status):
    api.outcome = TelstraError(status, "nope")
    with pytest.raises(TelstraError):
        lv.verify("+61400000403", -37.8, 144.9)


def test_no_fallback_outside_the_sandbox(api, monkeypatch):
    monkeypatch.setattr(client, "BASE_URL", "https://api.telstra.com/v1")
    api.outcome = TelstraError(401, "expired")
    with pytest.raises(TelstraError):
        lv.verify("+61412345678", -37.8, 144.9)
