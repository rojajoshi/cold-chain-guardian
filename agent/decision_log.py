"""Decision log (contract C7): one JSON line per new agent decision, appended to
data/decision_log.jsonl.

{"timestamp", "truck_id", "cause", "action", "explanation", "needs_approval", "approved"}

Every action is a recommendation for a human. needs_approval marks the ones that
go beyond talking to the driver or waiting: a reroute (off_route), a security
escalation (suspicious) and a quarantine check (tier 0, load may be over its limit).
approved is null when written; the operator's approve/reject is recorded later.
"""
import json
from datetime import datetime

from agent import tools
from core.ranker import TZ

FILENAME = "decision_log.jsonl"
APPROVAL_CAUSES = ("off_route", "suspicious")


def log_path():
    return tools.DATA / FILENAME


def needs_approval(truck: dict) -> bool:
    return truck.get("tier") == 0 or truck.get("cause") in APPROVAL_CAUSES


def entry(result: dict, truck: dict, now: datetime | None = None) -> dict:
    """The C7 record for one investigate() result."""
    return {"timestamp": (now or datetime.now(TZ)).isoformat(timespec="seconds"),
            "truck_id": result["truck_id"], "cause": result.get("cause"),
            "action": result["recommended_action"], "explanation": result["explanation"],
            "needs_approval": needs_approval(truck), "approved": None}


def append(record: dict) -> None:
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def read() -> list[dict]:
    """All logged decisions, oldest first (empty if there is no log yet)."""
    path = log_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
