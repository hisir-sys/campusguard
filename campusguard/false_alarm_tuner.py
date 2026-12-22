# Copyright (c) 2026 CampusGuard. All rights reserved. Proprietary and confidential; see LICENSE.
"""Learns from "False alarm" marks: a camera that keeps crying wolf gets a slightly higher threshold.

Pure logic so it can be tested without the interface. It only ever RAISES a threshold, in small steps,
with a hard ceiling, so it can reduce false alerts but cannot quietly blind a camera. Every change is
shown to the person with an Undo, and a fight the school confirmed pushes the other way: a camera with
recent confirmed fights is never made less sensitive.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

FALSE_STATUSES = {"FALSE_ALARM", "DISMISSED"}
CONFIRMED_STATUSES = {"CONFIRMED", "RESOLVED"}

WINDOW_DAYS = 3.0          # only recent reviews count
MIN_FALSE_ALARMS = 3       # one or two wrong alerts is normal
MIN_FALSE_SHARE = 0.7      # of the reviewed alerts, this share must be false
STEP = 0.03                # raise the threshold by 3 percentage points each time
CEILING = 0.10             # never raise a camera's offset above +10 points by this rule
COOLDOWN_HOURS = 6.0       # at most one automatic change per camera in this time


def _when(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def suggest_offset(
    incidents: Iterable[dict[str, Any]],
    camera_id: str,
    current_offset: float,
    now: datetime | None = None,
) -> tuple[float, int, int] | None:
    """Returns (new_offset, false_alarms, confirmed) when the camera should be made less sensitive."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    false_count = confirmed = 0
    for row in incidents:
        if row.get("camera_id") != camera_id:
            continue
        moment = _when(row.get("happened_at"))
        if moment is None or moment < since:
            continue
        status = str(row.get("status", ""))
        if status in FALSE_STATUSES:
            false_count += 1
        elif status in CONFIRMED_STATUSES:
            confirmed += 1
    if confirmed or false_count < MIN_FALSE_ALARMS:
        return None
    if false_count / (false_count + confirmed) < MIN_FALSE_SHARE:
        return None
    new_offset = round(min(CEILING, float(current_offset) + STEP), 2)
    if new_offset <= float(current_offset) + 1e-9:
        return None
    return new_offset, false_count, confirmed


class AutoTuneCooldown:
    """Remembers when each camera was last changed, so one burst of clicks is one adjustment."""

    def __init__(self) -> None:
        self._last: dict[str, datetime] = {}

    def ready(self, camera_id: str, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        last = self._last.get(camera_id)
        return last is None or now - last >= timedelta(hours=COOLDOWN_HOURS)

    def mark(self, camera_id: str, now: datetime | None = None) -> None:
        self._last[camera_id] = now or datetime.now(timezone.utc)
