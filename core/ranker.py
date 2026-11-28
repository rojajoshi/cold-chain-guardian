"""Tiers first (0 already unsafe, 1 suspicious), then score. Writes data/incidents.json (C3).

Run: python -m core.ranker   (reads data/fused_state.json)
"""
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from core.files import replace_retrying
from core.risk_model import score_truck

DATA = Path(__file__).resolve().parent.parent / "data"
TZ = ZoneInfo("Australia/Melbourne")


def rank(fused: list[dict]) -> list[dict]:
    """Score every dark truck (C2 objects with a cause), sort by (tier, -score), add rank 1..n.

    Online trucks (cause null) are skipped.
    """
    incidents = [score_truck(t) for t in fused if t.get("cause")]
    incidents.sort(key=lambda t: (t["tier"], -t["score"]))
    for i, t in enumerate(incidents, 1):
        t["rank"] = i
    return incidents


def write_incidents(incidents: list[dict], path: Path | str = DATA / "incidents.json",
                    warnings: list[dict] | None = None, dollars_saved: int = 0,
                    generated_at: datetime | None = None) -> dict:
    """Write the C3 incident list. Writes a temp file then os.replace, so readers
    never see a half-written file. Returns what was written.

    generated_at: when the list is for, e.g. the simulation clock (default: now).
    """
    result = {
        "generated_at": (generated_at or datetime.now(TZ)).isoformat(timespec="seconds"),
        "incidents": incidents,
        "planned_outage_warnings": warnings or [],
        "dollars_saved_aud": dollars_saved,
    }
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(result, f, indent=2)
        replace_retrying(tmp, path)  # retried while a reader (the dashboard) has it open
    except BaseException:
        os.unlink(tmp)
        raise
    return result


def main():
    fused = json.loads((DATA / "fused_state.json").read_text())
    incidents = rank(fused)
    write_incidents(incidents)
    for t in incidents:
        print(f"{t['rank']}. {t['truck_id']}  tier {t['tier']}  {t['cause']:<16} score {t['score']}")


if __name__ == "__main__":
    main()
