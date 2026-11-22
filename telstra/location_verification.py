"""Location Verification API (Beta, CAMARA 3.0.0). Used on the driver phone.

POST /location-verification/verify
Body: {"device": {"phoneNumber": "+61..."}, "area": {"areaType": "CIRCLE",
       "center": {"latitude": .., "longitude": ..}, "radius": 2000}}
Returns verificationResult TRUE / FALSE / PARTIAL.
Result depends only on the phone number in the sandbox. Min radius 1000 m,
centre must be inside Australia.
"""
from telstra.client import call

PATH = "/location-verification/verify"
MIN_RADIUS_M = 1000

ON_ROUTE = "TRUE"
OFF_ROUTE = "FALSE"
EDGE = "PARTIAL"
UNREACHABLE = "UNREACHABLE"


def verify(phone: str, lat: float, lng: float, radius_m: int = 2000) -> str:
    """Return "TRUE", "FALSE", "PARTIAL" or "UNREACHABLE"."""
    body = {
        "device": {"phoneNumber": phone},
        "area": {
            "areaType": "CIRCLE",
            "center": {"latitude": lat, "longitude": lng},
            "radius": max(int(radius_m), MIN_RADIUS_M),
        },
    }
    data = call("POST", PATH, body=body)
    return str(data.get("verificationResult", "")).upper()
