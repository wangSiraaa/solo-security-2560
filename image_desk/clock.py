"""Clock helpers; ``IMAGE_DESK_NOW`` makes deadline/grant demos deterministic."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone


def now() -> int:
    forced = os.environ.get("IMAGE_DESK_NOW")
    if forced:
        return int(float(forced))
    return int(time.time())


def iso(ts: int | float | None = None) -> str:
    value = now() if ts is None else int(ts)
    return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
