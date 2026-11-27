"""Write a fake data/fused_state.json (a list of C2 objects) for testing the ranker
without Thenuli's fusion.

One dark truck per demo cause, loads and values from data/trucks.json:
  T03 expected_gap, T04 tracker_fault, T05 no_coverage, T07 off_route, T09 suspicious
Temperatures, warming rates and positions are made up.

Run: python scripts/fake_fused.py
"""
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"

# Per-truck state that trucks.json doesn't hold: position, temps and the C2 cause + signals.
FAKE_STATE = {
    "T03": {  # pre-cooled, now inside the planned Geelong West outage; phone can't be reached either
        "circle_index": 3, "lat": -38.145, "lng": 144.34,
        "suburb": "Geelong West", "state": "VIC", "postcode": "3218",
        "driver_phone": "+61400004224",  # unreachable test number, as the simulator swaps it
        "last_temp_c": 3.0, "minutes_since_last_reading": 5, "t_out_c": 18, "k": 0.002,
        "cause": "expected_gap",
        "signals": {"tracker": "dark", "driver_phone": "unreachable", "network": "planned_outage"},
    },
    "T04": {
        "circle_index": 0, "lat": -37.8136, "lng": 144.9631,
        "suburb": "Melbourne", "state": "VIC", "postcode": "3000",
        "last_temp_c": 4.0, "minutes_since_last_reading": 25, "t_out_c": 18, "k": 0.002,
        "cause": "tracker_fault",
        "signals": {"tracker": "dark", "driver_phone": "on_route", "network": "healthy"},
    },
    "T05": {
        "circle_index": 1, "lat": -37.8000, "lng": 144.9000,
        "suburb": "Footscray", "state": "VIC", "postcode": "3011",
        "last_temp_c": 2.5, "minutes_since_last_reading": 20, "t_out_c": 18, "k": 0.002,
        "cause": "no_coverage",
        "signals": {"tracker": "dark", "driver_phone": "unreachable", "network": "current_outage"},
    },
    "T07": {  # vaccines on a 24 C day, so it's urgent
        "circle_index": 1, "lat": -37.865, "lng": 144.83,
        "suburb": "Altona North", "state": "VIC", "postcode": "3025",
        "last_temp_c": 4.2, "minutes_since_last_reading": 12, "t_out_c": 24, "k": 0.003,
        "cause": "off_route",
        "signals": {"tracker": "dark", "driver_phone": "off_route", "network": "healthy"},
    },
    "T09": {  # Werribee has no outage, so both devices dark reads as suspicious
        "circle_index": 2, "lat": -37.9600, "lng": 144.6600,
        "suburb": "Werribee", "state": "VIC", "postcode": "3030",
        "last_temp_c": 2.5, "minutes_since_last_reading": 14, "t_out_c": 18, "k": 0.002,
        "cause": "suspicious",
        "signals": {"tracker": "dark", "driver_phone": "unreachable", "network": "healthy"},
    },
}

TRUCK_FIELDS = ["truck_id", "route_id", "tracker_msisdn", "driver_phone",
                "load", "load_value_aud", "t_min_c", "t_max_c"]


def build_fused() -> list[dict]:
    trucks = {t["truck_id"]: t for t in json.loads((DATA / "trucks.json").read_text())}
    fused = []
    for truck_id, state in FAKE_STATE.items():
        base = {f: trucks[truck_id][f] for f in TRUCK_FIELDS}
        fused.append({"timestamp": "2026-11-20T10:15:00+11:00", **base,
                      "tracker_status": "dark", **state})
    return fused


def main():
    out = DATA / "fused_state.json"
    out.write_text(json.dumps(build_fused(), indent=2))
    print(f"Wrote {len(FAKE_STATE)} fake C2 trucks to {out}")


if __name__ == "__main__":
    main()
