# Telstra sandbox notes (checked 12 Nov 2026)

Base URL: `https://prod.okapi.ogw.evolve.okapi.telstra.com/telstradev/v1/sandbox`

## Location Verification (driver phone)
Result depends only on the phone number, not the circle.

| Test number | Result | Meaning for us |
|---|---|---|
| any normal number, e.g. +61412345678 | TRUE | on route |
| +61400002001 | FALSE | off route |
| +61400002002 | PARTIAL (matchRate 74) | edge of route |
| +61400004224 | 422 LOCATION_VERIFICATION.UNABLE_TO_LOCATE | unreachable |
| +61400000403 / +61400000404 | 403 / 404 | error handling |

Min radius 1000 m (else 422 INVALID_AREA). Centre must be in Australia.

## Network Availability
- Current outage (VIC): Footscray 3011
- Planned outage (VIC): Geelong West 3218
- Planned items include start_timestamp, end_timestamp, duration (s), root_cause, technology

## Location Retrieval
Always Melbourne CBD, 800 m circle, for normal numbers.

## Loss of Connectivity
Subscription only. No notifications in sandbox, simulator stands in.
