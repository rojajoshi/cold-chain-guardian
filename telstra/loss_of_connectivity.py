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
