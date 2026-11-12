"""IoT Loss of Connectivity API (subscription based).

POST/GET /loss-of-connectivity/v0/subscriptions, GET/DELETE /subscriptions/{id}
Headers: Accept, Content-Type application/json, Content-Language en-au, UUID correlation-id.
Sandbox: nothing stored, no notifications sent. MSISDN ending 403 or 409 fails for that number.
"""


def create_subscriptions(msisdns: list[str], notification_destination: str) -> dict:
    raise NotImplementedError
