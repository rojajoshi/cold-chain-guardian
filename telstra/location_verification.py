"""Location Verification API (Beta, CAMARA 3.0.0). Used on the driver phone.

POST /location-verification/verify
Body: {"device": {"phoneNumber": "+61..."}, "area": {"areaType": "CIRCLE",
       "center": {"latitude": .., "longitude": ..}, "radius": 2000}}
Returns verificationResult TRUE / FALSE / PARTIAL.

Sandbox: the result depends only on the phone number, not the circle.
  any normal number  -> TRUE
  +61400002001       -> FALSE
  +61400002002       -> PARTIAL
  +61400004224       -> 422 UNABLE_TO_LOCATE (we treat as UNREACHABLE)
Min radius 1000 m (else 422 INVALID_AREA). Centre must be inside Australia.
"""
from telstra.client import TelstraError, call

PATH = "/location-verification/verify"
MIN_RADIUS_M = 1000

ON_ROUTE = "TRUE"
OFF_ROUTE = "FALSE"
EDGE = "PARTIAL"
UNREACHABLE = "UNREACHABLE"


def _error_codes(body) -> str:
    """Flatten whatever error body the API returned into one searchable string."""
    return str(body).upper()


def verify(phone: str, lat: float, lng: float, radius_m: int = 2000) -> str:
    """Return "TRUE", "FALSE", "PARTIAL" or "UNREACHABLE".

    Other errors (403, 404, bad area, expired token) are raised as TelstraError
    so they are never mistaken for "driver unreachable".
    """
    body = {
        "device": {"phoneNumber": phone},
        "area": {
            "areaType": "CIRCLE",
            "center": {"latitude": lat, "longitude": lng},
            "radius": max(int(radius_m), MIN_RADIUS_M),
        },
    }
    try:
        data = call("POST", PATH, body=body)
    except TelstraError as err:
        if err.status == 422 and "UNABLE_TO_LOCATE" in _error_codes(err.body):
            return UNREACHABLE
        raise
    return str(data.get("verificationResult", "")).upper()


def verify_circle(phone: str, circle: dict) -> str:
    """Verify against one route circle from data/routes.json."""
    return verify(phone, circle["lat"], circle["lng"], circle.get("radius_m", 2000))


if __name__ == "__main__":
    melbourne = {"lat": -37.8136, "lng": 144.9631, "radius_m": 2000}
    tests = [
        ("+61412345678", "TRUE"),
        ("+61400002001", "FALSE"),
        ("+61400002002", "PARTIAL"),
        ("+61400004224", "UNREACHABLE"),
        ("+61400000403", "error 403"),
        ("+61400000404", "error 404"),
    ]
    for phone, expected in tests:
        try:
            got = verify_circle(phone, melbourne)
        except TelstraError as err:
            got = f"error {err.status}"
        mark = "ok" if got == expected else "MISMATCH"
        print(f"{phone}: {got:<12} (expected {expected}) {mark}")
