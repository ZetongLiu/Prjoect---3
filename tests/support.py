"""Shared access to the official pages recorded by `cbtalks check-sources --record`."""
from __future__ import annotations

import os
from datetime import datetime

from cbtalks.recording import Recorded

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sources")


def recorded() -> Recorded:
    return Recorded(FIXTURES)


def recorded_at(rec: Recorded) -> datetime:
    """When the recording finished: adapters judge "upcoming" and the current year against it."""
    return max(rec.fetched_at(url) for url in rec.manifest)
