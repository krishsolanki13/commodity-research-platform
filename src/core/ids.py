"""Identifiers made from the time.

Two launches in the same second would share an identifier made from the time
alone, and the second would write over the folder of the first. Six random hex
digits after the time keep them apart. The random part is joined with a hyphen,
so the text still splits on underscores into date, time and names.
"""

from __future__ import annotations

import datetime
import secrets


def time_stamped_id(*parts: str) -> str:
    """Return YYYYMMDD_HHMMSS-a1b2c3 followed by the parts, joined by underscores."""
    stamp = datetime.datetime.now(tz=datetime.UTC).strftime("%Y%m%d_%H%M%S")
    return "_".join([f"{stamp}-{secrets.token_hex(3)}", *parts])
