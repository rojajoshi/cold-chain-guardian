"""IoT Loss of Connectivity API (subscription based). Used on the tracker SIMs.

POST   /loss-of-connectivity/v0/subscriptions        create
GET    /loss-of-connectivity/v0/subscriptions        list
GET    /loss-of-connectivity/v0/subscriptions/{id}   get one
DELETE /loss-of-connectivity/v0/subscriptions/{id}   delete
Headers: Accept, Accept-Charset, Content-Type application/json,
Content-Language en-au, UUID correlation-id (all set by telstra.client).

Create body (confirmed live, msisdn is a LIST inside one entry):
  {"monitoringType": "LOSS_OF_CONNECTIVITY",
   "subscriptions": [{"msisdn": ["61412345604", ...], "notificationDestination": "https://..."}]}
Response 201 "successful", or 207 "partial_success" when some numbers fail:
  {"status": 207, "message": "partial_success",
   "subscriptions": [{"subscriptionId", "msisdn", "status": 201, "notificationDestination"}],
   "errors": [{"type": "AUTHORIZATION_ERROR" | "SUBSCRIPTION_EXISTS", "status": 403 | 409,
               "msisdn", "message-content"}]}
subscriptionId encodes the MSISDN, e.g. 00000000-0000-4000-8000-061412345604.

At setup we subscribe every tracker SIM. In production Telstra then pushes a
notification to notificationDestination when a SIM drops off the network: that
is our "went dark" trigger. The sandbox stores nothing and sends no
notifications, so the simulator stands in for them.

Sandbox triggers: MSISDN ending 403 -> AUTHORIZATION_ERROR, ending 409 ->
SUBSCRIPTION_EXISTS. Correlation-id starting 00000500 / 00000503 -> 500 / 503.

Run: python -m telstra.loss_of_connectivity   (subscribes the demo fleet, lists, gets, deletes)
"""
import json
import os
from pathlib import Path

from telstra.client import call

BASE = "/loss-of-connectivity/v0/subscriptions"
MONITORING_TYPE = "LOSS_OF_CONNECTIVITY"
DATA = Path(__file__).resolve().parent.parent / "data"

# Where Telstra would POST notifications. The sandbox never calls it, so a
# placeholder is fine; set LOC_NOTIFICATION_URL in .env for a real webhook.
DEFAULT_DESTINATION = os.getenv(
    "LOC_NOTIFICATION_URL", "https://example.com/cold-chain-guardian/loss-of-connectivity")

ALREADY_SUBSCRIBED = "SUBSCRIPTION_EXISTS"


def create_subscriptions(msisdns: list[str], notification_destination: str = DEFAULT_DESTINATION) -> dict:
    """Subscribe SIMs (MSISDNs like "61412345604") in one request. Returns the raw response.

    A 207 partial success is returned, not raised: read the "errors" list.
    """
    if not msisdns:
        raise ValueError("need at least one MSISDN")
    body = {
        "monitoringType": MONITORING_TYPE,
        "subscriptions": [{"msisdn": list(msisdns), "notificationDestination": notification_destination}],
    }
    return call("POST", BASE, body=body)


def list_subscriptions() -> dict:
    return call("GET", BASE)


def get_subscription(subscription_id: str) -> dict:
    return call("GET", f"{BASE}/{subscription_id}")


def delete_subscription(subscription_id: str):
    return call("DELETE", f"{BASE}/{subscription_id}")


def results_by_msisdn(response: dict) -> dict:
    """Per-number outcome from a create response.

    {msisdn: {"ok": True, "subscription_id": ...}} for created numbers,
    {msisdn: {"ok": True, "subscription_id": None, "note": "already subscribed"}} for 409,
    {msisdn: {"ok": False, "error": "403 AUTHORIZATION_ERROR: ..."}} for other failures.
    """
    results = {}
    for sub in response.get("subscriptions", []) or []:
        results[str(sub["msisdn"])] = {"ok": True, "subscription_id": sub.get("subscriptionId")}
    for err in response.get("errors", []) or []:
        msisdn = str(err.get("msisdn"))
        if err.get("type") == ALREADY_SUBSCRIBED:
            results[msisdn] = {"ok": True, "subscription_id": None, "note": "already subscribed"}
        else:
            results[msisdn] = {"ok": False,
                               "error": f"{err.get('status')} {err.get('type')}: {err.get('message-content', '')}"}
    return results


def subscribe_fleet(trucks: list[dict], notification_destination: str = DEFAULT_DESTINATION) -> dict:
    """Subscribe every tracker SIM in one request. Returns results_by_msisdn().

    Errors for the whole request (expired token, 500, 503) are raised as TelstraError.
    """
    msisdns = [t["tracker_msisdn"] for t in trucks]
    return results_by_msisdn(create_subscriptions(msisdns, notification_destination))


if __name__ == "__main__":
    trucks = json.loads((DATA / "trucks.json").read_text())
    print("Subscribing tracker SIMs (plus two sandbox trigger numbers)...")
    trucks += [{"tracker_msisdn": "61400000403"}, {"tracker_msisdn": "61400000409"}]
    results = subscribe_fleet(trucks)
    for msisdn, r in results.items():
        if r["ok"]:
            print(f"  {msisdn}: {r.get('note') or 'subscribed ' + str(r['subscription_id'])}")
        else:
            print(f"  {msisdn}: FAILED {r['error']}")

    listed = list_subscriptions().get("subscriptions", [])
    print(f"List: {len(listed)} subscriptions (sandbox always returns the same sample list)")

    first = next((r["subscription_id"] for r in results.values() if r.get("subscription_id")), None)
    if first:
        got = get_subscription(first)
        print(f"Get {first}: msisdn {got.get('msisdn')}")
        delete_subscription(first)
        print(f"Delete {first}: ok")
