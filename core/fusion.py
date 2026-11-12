"""Signal fusion: tracker + driver phone + network -> most likely cause.

Causes: tracker_fault, patchy_coverage, off_route, suspicious, no_coverage, expected_gap.
See the Decision Logic table in README.md.
"""


def diagnose(tracker: str, phone: str, network: str) -> str:
    raise NotImplementedError
