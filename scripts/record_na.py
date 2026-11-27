"""Record live Network Availability responses for every suburb on the demo routes.

network_availability.get_status() replays data/recorded/na_<suburb>_<postcode>.json
when the live call fails (e.g. expired token), so every route suburb needs one.
Existing recordings are kept unless --force is given.

Run (needs a fresh TELSTRA_TOKEN in .env):
  python -m scripts.record_na            # record missing suburbs only
  python -m scripts.record_na --force    # re-record all of them
"""
import argparse
import json
from pathlib import Path

from telstra import client
from telstra import network_availability as na

DATA = Path(__file__).resolve().parent.parent / "data"


def route_suburbs(routes_path: Path = DATA / "routes.json") -> list[tuple[str, str, str]]:
    """Unique (suburb, state, postcode) on every route, in route order."""
    seen, out = set(), []
    for route in json.loads(routes_path.read_text()):
        for c in route["circles"]:
            key = (c["suburb"], c["state"], c["postcode"])
            if key not in seen:
                seen.add(key)
                out.append(key)
    return out


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--force", action="store_true", help="re-record suburbs that already have a file")
    args = p.parse_args(argv)

    na.RECORDED_DIR.mkdir(parents=True, exist_ok=True)
    for suburb, state, postcode in route_suburbs():
        path = na.recorded_path(suburb, postcode)
        if path.exists() and not args.force:
            print(f"  {suburb} {postcode}: kept existing {path.name}")
            continue
        # Call the API directly: get_status() would fall back to a recording on failure.
        data = client.call("GET", na.PATH, params={"suburb": suburb.lower(), "state": state.upper(),
                                                   "postcode": postcode})
        path.write_text(json.dumps(data, indent=2) + "\n")
        kinds = [k for k in ("current", "near_future", "far_future") if data.get(k)]
        print(f"  {suburb} {postcode}: recorded {path.name} ({', '.join(kinds) or 'no outages'})")


if __name__ == "__main__":
    main()
