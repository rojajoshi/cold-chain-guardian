"""Network Availability API.

GET /network-availability/v1/status?suburb=...&state=...&postcode=...
Response lists: current, past, near_future, far_future. Each item has
start_timestamp, end_timestamp, duration (s), root_cause, is_planned, technology.

Sandbox test suburbs (VIC):
  Footscray 3011     -> current outage
  Geelong West 3218  -> planned outage
"""


def get_status(suburb: str, state: str, postcode: str) -> dict:
    raise NotImplementedError
