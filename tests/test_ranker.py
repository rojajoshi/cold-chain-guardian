import json

from core.ranker import rank, write_incidents


def make_truck(**overrides) -> dict:
    """A minimal C2 object: vaccine load, warm day, tracker dark 12 min."""
    truck = {
        "truck_id": "T07",
        "lat": -37.865, "lng": 144.83,
        "load": "Vaccines", "load_value_aud": 42000,
        "t_min_c": 2, "t_max_c": 8,
        "t_out_c": 24, "k": 0.002,
        "last_temp_c": 4.0,
        "minutes_since_last_reading": 12,
        "cause": "off_route",
        "signals": {"tracker": "dark", "driver_phone": "off_route", "network": "healthy"},
    }
    truck.update(overrides)
    return truck


def test_suspicious_beats_bigger_tier_2_score():
    # Cold day: suspicious truck has security risk only, smaller than the off-route truck's score.
    suspicious = make_truck(truck_id="T09", cause="suspicious", t_out_c=6, load_value_aud=15000)
    off_route = make_truck(truck_id="T07", cause="off_route")

    ranked = rank([off_route, suspicious])

    assert [t["truck_id"] for t in ranked] == ["T09", "T07"]
    assert ranked[0]["tier"] == 1 and ranked[1]["tier"] == 2
    assert ranked[1]["score"] > ranked[0]["score"]


def test_tier_0_always_first():
    # Cheap load already over its limit vs a big suspicious load and a big off-route load.
    unsafe = make_truck(truck_id="T01", cause="no_coverage", last_temp_c=9, load_value_aud=500)
    suspicious = make_truck(truck_id="T09", cause="suspicious", load_value_aud=100000)
    off_route = make_truck(truck_id="T07", cause="off_route", load_value_aud=100000)

    ranked = rank([suspicious, off_route, unsafe])

    assert ranked[0]["truck_id"] == "T01"
    assert ranked[0]["tier"] == 0
    assert ranked[0]["score"] < ranked[1]["score"]


def test_ranks_are_1_to_n_and_online_trucks_skipped():
    fused = [make_truck(truck_id=f"T{i:02}") for i in range(4)]
    fused.append(make_truck(truck_id="T99", cause=None))  # online truck, no cause

    ranked = rank(fused)

    assert [t["rank"] for t in ranked] == [1, 2, 3, 4]
    assert "T99" not in {t["truck_id"] for t in ranked}


def test_output_file_is_valid_c3_json(tmp_path):
    path = tmp_path / "incidents.json"
    incidents = rank([make_truck(), make_truck(truck_id="T09", cause="suspicious")])

    write_incidents(incidents, path)

    data = json.loads(path.read_text())
    assert set(data) == {"generated_at", "incidents", "planned_outage_warnings", "dollars_saved_aud"}
    assert data["planned_outage_warnings"] == []
    assert data["dollars_saved_aud"] == 0
    assert [i["truck_id"] for i in data["incidents"]] == ["T09", "T07"]
    assert list(tmp_path.iterdir()) == [path]  # no temp file left behind


def test_generated_at_can_be_the_sim_clock(tmp_path):
    from datetime import datetime

    from core.ranker import TZ
    path = tmp_path / "incidents.json"
    write_incidents([], path, generated_at=datetime(2026, 11, 27, 10, 30, tzinfo=TZ))
    assert json.loads(path.read_text())["generated_at"] == "2026-11-27T10:30:00+11:00"
    write_incidents([], path)  # default: now, with the Melbourne offset
    assert datetime.fromisoformat(json.loads(path.read_text())["generated_at"]).utcoffset() is not None
