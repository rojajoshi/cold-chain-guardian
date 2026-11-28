"""Simulated "$ saved": the load value of loads the system helped protect.

A load counts as protected (each truck once) when:
  - the planner warned about a planned outage ahead and the load was pre-cooled
    (precooled: the truck ids that were; if not given, every warned truck counts),
    while the truck is not a problem incident (a warned truck whose fridge failed
    or that went off route wasn't saved by the warning), or
  - it is an expected_gap incident: a flagged, pre-cooled truck now inside its
    outage (stays counted after its warning is no longer upcoming), or
  - it is a pre-cooled truck inside its planned outage whose tracker stayed
    online (in_outage: the flagged truck ids), counted like a warned one, or
  - the operator approved the agent's action for it (latest decision-log line
    for that truck has approved: true), e.g. a reroute to the nearest depot.
A load that is already unsafe (tier 0) is never counted: that loss has happened.

This is a demo figure from simulated trucks and loads, not a measured saving,
and should be labelled "simulated" wherever it is shown. It fills C3's
dollars_saved_aud (an int, AUD).
"""
import json

from agent import decision_log, tools

TRUCKS_FILE = "trucks.json"  # static load data: truck_id, load, load_value_aud


def _load_values() -> dict[str, int]:
    path = tools.DATA / TRUCKS_FILE
    if not path.exists():
        return {}
    return {t["truck_id"]: t.get("load_value_aud", 0) for t in json.loads(path.read_text())}


def protected_trucks(incidents: list[dict], warnings: list[dict],
                     decisions: dict[str, dict] | None = None,
                     precooled: set[str] | None = None,
                     in_outage: set[str] | None = None) -> set[str]:
    """Truck ids whose load counts as protected (see module docstring)."""
    if decisions is None:
        decisions = decision_log.latest_decisions()
    unsafe = {i["truck_id"] for i in incidents if i.get("tier") == 0}
    problem = {i["truck_id"] for i in incidents if i.get("cause") != "expected_gap"}
    warned = {w["truck_id"] for w in warnings} | set(in_outage or ())  # an outage entered was warned about
    if precooled is not None:
        warned &= set(precooled)
    in_gap = {i["truck_id"] for i in incidents if i.get("cause") == "expected_gap"}
    approved = {t for t, d in decisions.items() if d.get("approved") is True}
    return ((warned - problem) | in_gap | approved) - unsafe


def dollars_saved(incidents: list[dict], warnings: list[dict],
                  decisions: dict[str, dict] | None = None,
                  load_values: dict[str, int] | None = None,
                  precooled: set[str] | None = None,
                  in_outage: set[str] | None = None) -> int:
    """Simulated AUD value of protected loads, for write_incidents(dollars_saved=...).

    decisions defaults to the decision log's latest line per truck; precooled
    (trucks actually pre-cooled, e.g. the sim's precool events) to every warned
    truck; in_outage: trucks inside a planned outage now (planned_outage_flagged);
    load_values to data/trucks.json, with an incident's own load_value_aud
    preferred.
    """
    values = dict(_load_values() if load_values is None else load_values)
    values.update({i["truck_id"]: i["load_value_aud"] for i in incidents if "load_value_aud" in i})
    return int(sum(values.get(t, 0) for t in protected_trucks(incidents, warnings, decisions, precooled, in_outage)))
