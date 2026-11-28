"""File helpers shared by the writers of the data files.

On Windows, os.replace onto a file fails with PermissionError ("Access is
denied") while another process has that file open, e.g. the dashboard reading
data/incidents.json every 2 s. A reader holds it for milliseconds, so the
writers retry briefly instead of crashing.
"""
import os
import time

REPLACE_TRIES = 20
REPLACE_DELAY_S = 0.05  # up to ~1 s in all
_sleep = time.sleep  # patched in tests


def replace_retrying(src, dst, tries: int = REPLACE_TRIES, delay_s: float = REPLACE_DELAY_S) -> None:
    """os.replace(src, dst), retried on PermissionError; re-raises after the last try."""
    for attempt in range(1, tries + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == tries:
                raise
            _sleep(delay_s)
