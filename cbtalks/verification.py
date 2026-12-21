"""When an office counts as live-verified.

One rule for the source check, the coverage view and the freshness report: a
channel is verified when a real reading of it showed an entry credited to the
head in office and an entry the tracker credibly left out, so the check proves
that attribution both accepts and refuses. An entry with no speaker named, or
one only waiting for material, proves neither.
"""
from __future__ import annotations

CREDIBLE_EXCLUSIONS = frozenset({"non-head", "outside-tenure", "notice", "not-talk"})


def verdict(head_example, exclusion_example) -> str:
    """verified, head only, exclusion only or unverified."""
    if head_example and exclusion_example:
        return "verified"
    if head_example:
        return "head only"
    if exclusion_example:
        return "exclusion only"
    return "unverified"


def office_verdicts(conn) -> dict[str, str]:
    """Each office's verdict from the latest examples its routes' readings showed."""
    found: dict[str, list[bool]] = {}
    for row in conn.execute("SELECT office_id, head_example, exclusion_example FROM route_state"):
        seen = found.setdefault(row["office_id"], [False, False])
        seen[0] = seen[0] or bool(row["head_example"])
        seen[1] = seen[1] or bool(row["exclusion_example"])
    return {office: verdict(head, excl) for office, (head, excl) in found.items()}
