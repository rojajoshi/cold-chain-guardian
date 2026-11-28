"""End-to-end demo: one loop over every component, one simulated minute per tick.

Each tick:
  simulator    -> C1 fleet state                    data/fleet_state.json
  planner      -> pre-cool warnings (C6) + gaps      data/expected_gaps.json
  fusion       -> cause + signals (C2)               data/fused_state.json
  ranker       -> ranked incidents (C3), with the warnings and simulated $ saved
                  (a warned load counts once the sim has pre-cooled it, and
                  keeps counting inside its outage)
                                                     data/incidents.json
  agent        -> investigates the top 3, logs new decisions (C7)
                                                     data/decision_log.jsonl

Planner: runs once, at the start, with demo alignment (recorded responses only,
no live call; the first planned window is moved onto the sim clock). The gaps
stay fixed for the run, and each tick the warnings are rebuilt from them so
minutes_until_outage counts down. A warning is dropped once its truck has
entered the outage; from then on the truck is an expected_gap incident.
Re-planning every tick would re-anchor the demo window to whichever truck is
first at that moment, so the window would jump around.

Fusion calls the Telstra sandbox for dark trucks (one network lookup per suburb
per tick); on an expired token it falls back to recorded / known answers.
The agent only calls the LLM when a truck's cause, tier or time band changed;
--no-llm uses the offline template throughout. With OLLAMA_MODEL set and
OLLAMA_FOR_INVESTIGATE true, the model is loaded first (warm-up) so the first
Ollama call doesn't pay the load time.

Each run starts a fresh decision log; the previous run's log is moved to
data/decision_log.prev.jsonl (replacing the one before it).

Run: python -m scripts.run_demo --ticks 30 --speed 0 [--no-llm]
  --speed = real seconds between ticks (0 = as fast as possible)
"""
import argparse
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path

from agent import decision_log, detective, savings, tools
from core import fusion, outage_planner, ranker
from simulator import fleet_sim

DATA = Path(__file__).resolve().parent.parent / "data"
TOP_N = 3
PREV_LOG = "decision_log.prev.jsonl"


def enters_outage(gap: dict) -> datetime:
    """When the truck goes out of contact: max(ETA, window start), as in the planner."""
    return max(datetime.fromisoformat(gap["eta"]), datetime.fromisoformat(gap["start"]))


def current_warnings(trucks: list[dict], gaps: list[dict], now: datetime) -> list[dict]:
    """C6 warnings for the gaps each truck has not entered yet, soonest first.

    Only online trucks get one: a dark truck is a current incident (its ETAs are
    stale and its own action comes first). trucks: after apply_expected_gaps, so
    a truck already flagged inside its gap (it can lose contact before its ETA to
    the suburb centre) gets no warning either.
    """
    by_id = {t["truck_id"]: t for t in trucks
             if t.get("tracker_status") == "online" and not t.get("planned_outage_flagged")}
    out = [outage_planner.warning(by_id[g["truck_id"]], g, now) for g in gaps
           if g["truck_id"] in by_id and now < enters_outage(g)]
    return sorted(out, key=lambda w: w["minutes_until_outage"])


def start_fresh_log(data: Path) -> Path | None:
    """Move the last run's decision log to PREV_LOG so this run starts empty.
    Returns where it went, or None if there was no log."""
    log = decision_log.log_path()
    if not log.exists():
        return None
    prev = Path(data) / PREV_LOG
    os.replace(log, prev)
    return prev


class Demo:
    """The pipeline's state between ticks; tick() runs one full cycle."""

    def __init__(self, data: Path = DATA, scenario: Path | None = None, use_llm: bool = True,
                 seed: int = 0):
        self.data = Path(data)
        self.use_llm = use_llm
        self.fleet = fleet_sim.load_fleet(Path(scenario or DATA / "scenario.json"), seed=seed)
        self.routes = fusion.load_routes(DATA / "routes.json")
        self.partial_streaks: dict = {}
        tools.DATA = self.data  # the agent reads incidents and writes the decision log here
        detective.clear_cache()
        self.prev_log = start_fresh_log(self.data)

        trucks = self.fleet.state()
        self.gaps = outage_planner.plan(trucks, self.fleet.clock.now, demo_align=True,
                                        routes=outage_planner.load_routes(DATA / "routes.json"))[1]
        outage_planner.write_gaps(self.gaps, self.fleet.clock.now, demo_aligned=True,
                                  path=self.data / "expected_gaps.json")

    def tick(self) -> dict:
        """Advance the sim one step and run everything once. Returns this tick's summary."""
        n_fired = len(self.fleet.fired)
        trucks = self.fleet.tick()
        now = self.fleet.clock.now
        fleet_sim.write_fleet_state(trucks, self.data / "fleet_state.json")

        flagged = outage_planner.apply_expected_gaps(trucks, now, self.data / "expected_gaps.json")
        warnings = current_warnings(flagged, self.gaps, now)
        precooled = {e["truck_id"] for e in self.fleet.fired if e["event"] == "precool"}

        started = time.perf_counter()
        fused = fusion.fuse_fleet(flagged, self.routes, self.partial_streaks, now=now)
        fusion.write_fused(fused, self.data / "fused_state.json")
        fusion_s = time.perf_counter() - started

        incidents = ranker.rank(fused)
        in_outage = {t["truck_id"] for t in flagged if t.get("planned_outage_flagged")}
        saved = savings.dollars_saved(incidents, warnings, precooled=precooled, in_outage=in_outage,
                                      load_values={t["truck_id"]: t["load_value_aud"] for t in trucks})
        ranker.write_incidents(incidents, self.data / "incidents.json", warnings=warnings,
                               dollars_saved=saved, generated_at=now)

        started = time.perf_counter()
        investigations = [detective.investigate(i["truck_id"], use_llm=self.use_llm, now=now)
                          for i in incidents[:TOP_N]]
        agent_s = time.perf_counter() - started

        return {"minute": self.fleet.clock.minute, "now": now, "events": self.fleet.fired[n_fired:],
                "incidents": incidents, "warnings": warnings, "dollars_saved": saved,
                "investigations": investigations, "fusion_s": fusion_s, "agent_s": agent_s}


# ---------------------------------------------------------------- printing

def _left(minutes) -> str:
    return "no limit" if minutes is None else f"{round(minutes)}m left"


def format_tick(s: dict) -> str:
    top = ", ".join(f"#{i['rank']} {i['truck_id']} {i['cause']} t{i['tier']} {_left(i['worst_case_minutes_left'])}"
                    for i in s["incidents"][:TOP_N]) or "none"
    warn = ", ".join(f"{w['truck_id']} in {w['minutes_until_outage']}m" for w in s["warnings"]) or "none"
    lines = [f"min {s['minute']:>3} {s['now']:%H:%M} | dark {len(s['incidents'])} | top: {top} | "
             f"pre-cool: {warn} | saved ${s['dollars_saved']:,} (simulated) | "
             f"fusion {s['fusion_s']:.1f}s agent {s['agent_s']:.1f}s"]
    for e in s["events"]:
        detail = f" {e['state']}" if e["event"] == "phone" else ""
        lines.append(f"    event: {e['truck_id']} {e['event']}{detail}")
    for r in s["investigations"]:
        if not r["cached"]:
            source = f"{r['mode']} {r['model']}" if r.get("model") else r["mode"]  # which model answered
            lines.append(f"    agent {r['truck_id']} [{source}, {r['confidence']}]: {r['explanation']}\n"
                         f"        -> {r['recommended_action']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description="Run the whole pipeline on the simulated fleet")
    p.add_argument("--ticks", type=int, default=30)
    p.add_argument("--speed", type=float, default=1.0, help="real seconds between ticks (0 = as fast as possible)")
    p.add_argument("--no-llm", action="store_true", help="agent uses the offline template, no LLM calls")
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="    %(levelname)s %(name)s: %(message)s")

    if not a.no_llm and detective.ollama_model() and detective.ollama_for_investigate():
        took = detective.warm_up_ollama()
        print(f"Ollama {detective.ollama_model()} "
              + (f"loaded in {took:.1f}s (kept {detective.OLLAMA_KEEP_ALIVE})" if took is not None
                 else "warm-up failed, calls will fall back as usual"))
    demo = Demo(use_llm=not a.no_llm, seed=a.seed)
    if demo.prev_log:
        print(f"Previous decision log moved to {demo.prev_log}")
    print(f"Demo start {demo.fleet.clock.now:%Y-%m-%d %H:%M %Z} | LLM {'off' if a.no_llm else 'on'} | "
          f"{len(demo.gaps)} planned-outage gaps: "
          + ", ".join(f"{g['truck_id']} {g['suburb']} {g['start'][11:16]}-{g['end'][11:16]}" for g in demo.gaps))
    for n in range(a.ticks):
        if n and a.speed:
            time.sleep(a.speed)
        print(format_tick(demo.tick()), flush=True)

    doc = json.loads((demo.data / "incidents.json").read_text())
    print(f"\nWrote {demo.data / 'incidents.json'}: {len(doc['incidents'])} incidents, "
          f"{len(doc['planned_outage_warnings'])} warnings, dollars_saved_aud {doc['dollars_saved_aud']}")


if __name__ == "__main__":
    main()
