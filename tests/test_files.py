"""os.replace retried while a reader has the target open (Windows "Access is denied")."""
import json
import os
from datetime import datetime

import pytest

from core import files, outage_planner, ranker
from core.ranker import TZ
from simulator import fleet_sim

REAL_REPLACE = os.replace


@pytest.fixture
def flaky(monkeypatch):
    """os.replace (as core.files sees it) fails `fails` times with PermissionError, then works."""
    state = {"fails": 1, "calls": 0, "sleeps": []}

    def replace(src, dst):
        state["calls"] += 1
        if state["calls"] <= state["fails"]:
            raise PermissionError(5, "Access is denied", str(dst))
        REAL_REPLACE(src, dst)
    monkeypatch.setattr(files.os, "replace", replace)
    monkeypatch.setattr(files, "_sleep", lambda s: state["sleeps"].append(s))
    return state


def test_one_failed_replace_is_retried(flaky, tmp_path):
    src, dst = tmp_path / "new.json", tmp_path / "incidents.json"
    src.write_text("new")
    dst.write_text("old")
    files.replace_retrying(src, dst)
    assert dst.read_text() == "new" and not src.exists()
    assert flaky["calls"] == 2 and flaky["sleeps"] == [files.REPLACE_DELAY_S]


def test_gives_up_after_the_last_try(flaky, tmp_path):
    flaky["fails"] = 99
    src = tmp_path / "new.json"
    src.write_text("new")
    with pytest.raises(PermissionError):
        files.replace_retrying(src, tmp_path / "incidents.json", tries=3)
    assert flaky["calls"] == 3


def test_ranker_write_survives_a_reader(flaky, tmp_path):
    path = tmp_path / "incidents.json"
    ranker.write_incidents([], path)
    assert json.loads(path.read_text())["incidents"] == [] and flaky["calls"] == 2
    assert [p.name for p in tmp_path.iterdir()] == ["incidents.json"]  # no temp file left


def test_simulator_write_survives_a_reader(flaky, tmp_path):
    path = tmp_path / "fleet_state.json"
    fleet_sim.write_fleet_state([{"truck_id": "T01"}], path)
    assert json.loads(path.read_text()) == [{"truck_id": "T01"}] and flaky["calls"] == 2


def test_planner_write_survives_a_reader(flaky, tmp_path):
    path = tmp_path / "expected_gaps.json"
    outage_planner.write_gaps([], datetime(2026, 11, 27, 10, tzinfo=TZ), path=path)
    assert json.loads(path.read_text())["gaps"] == [] and flaky["calls"] == 2


def test_other_errors_are_not_retried(monkeypatch, tmp_path):
    calls = []

    def replace(src, dst):
        calls.append(dst)
        raise FileNotFoundError(src)
    monkeypatch.setattr(files.os, "replace", replace)
    with pytest.raises(FileNotFoundError):
        files.replace_retrying(tmp_path / "a", tmp_path / "b")
    assert len(calls) == 1
