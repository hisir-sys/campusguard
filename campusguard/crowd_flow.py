# Copyright (c) 2026 CampusGuard. All rights reserved. Proprietary and confidential; see LICENSE.
"""Tells a rush of people from a fight, using how the tracked people MOVE across the picture.

A fight model looks at motion and shapes, and a crowd running for the gate (assembly, dismissal, a bell,
a corridor at break) looks like violent motion to it. The difference that is visible to a plain tracker:
in a rush most people travel across the picture at speed, while in a fight the people involved stay roughly
where they are and the rest of the people are standing, walking slowly or watching.

When a rush is seen, the app asks the fight model for more evidence before it alerts (see FightDecision).
Pure logic, no interface or model needed, so it is easy to test.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Iterable

WINDOW_SECONDS = 1.6        # how far back movement is measured
MIN_SPAN_SECONDS = 0.7      # a person needs at least this much history to be judged
HOLD_SECONDS = 3.0          # keep the "rush" state a little after it stops, so one quiet moment does not end it

RUSH_MIN_PEOPLE = 5
RUSH_SPEED = 1.2            # body heights per second: a run or a very fast walk
RUSH_FRACTION = 0.5         # half of the people at that speed is a rush

FLOW_MIN_PEOPLE = 6
FLOW_SPEED = 0.6            # an ordinary walk
FLOW_FRACTION = 0.7
FLOW_COHERENCE = 0.7        # 1.0 = everyone heads the same way (a corridor emptying out)


@dataclass(frozen=True)
class FlowReading:
    people: int = 0
    fast_fraction: float = 0.0
    moving_fraction: float = 0.0
    coherence: float = 0.0
    crowd: bool = False
    kind: str = ""


class CrowdFlow:
    def __init__(self) -> None:
        self._tracks: dict[int, deque[tuple[float, float, float, float]]] = {}   # id -> (t, x, y, height)
        self._crowd_until = 0.0
        self.last = FlowReading()

    def reset(self) -> None:
        self._tracks.clear()
        self._crowd_until = 0.0
        self.last = FlowReading()

    def update(self, people: Iterable, now: float) -> FlowReading:
        """`people` need .track_id, .center (x, y) and .bbox (x1, y1, x2, y2). Returns the current reading."""
        seen = set()
        for person in people:
            height = float(max(1, person.bbox[3] - person.bbox[1]))
            history = self._tracks.setdefault(int(person.track_id), deque())
            history.append((now, float(person.center[0]), float(person.center[1]), height))
            while history and now - history[0][0] > WINDOW_SECONDS:
                history.popleft()
            seen.add(int(person.track_id))
        for track_id in list(self._tracks):
            if track_id not in seen:
                del self._tracks[track_id]

        velocities: list[tuple[float, float, float]] = []      # (speed in body heights/s, dx, dy)
        for history in self._tracks.values():
            first, last = history[0], history[-1]
            span = last[0] - first[0]
            if span < MIN_SPAN_SECONDS:
                continue
            height = sum(item[3] for item in history) / len(history)
            dx, dy = (last[1] - first[1]) / (height * span), (last[2] - first[2]) / (height * span)
            velocities.append((math.hypot(dx, dy), dx, dy))

        count = len(velocities)
        fast = sum(1 for speed, _, _ in velocities if speed >= RUSH_SPEED)
        moving = [(speed, dx, dy) for speed, dx, dy in velocities if speed >= FLOW_SPEED]
        coherence = 0.0
        if moving:
            unit = [(dx / speed, dy / speed) for speed, dx, dy in moving]
            coherence = math.hypot(sum(u[0] for u in unit), sum(u[1] for u in unit)) / len(unit)
        fast_fraction = fast / count if count else 0.0
        moving_fraction = len(moving) / count if count else 0.0

        kind = ""
        if count >= RUSH_MIN_PEOPLE and fast_fraction >= RUSH_FRACTION:
            kind = "rush"
        elif count >= FLOW_MIN_PEOPLE and moving_fraction >= FLOW_FRACTION and coherence >= FLOW_COHERENCE:
            kind = "flow"
        if kind:
            self._crowd_until = now + HOLD_SECONDS
        crowd = now < self._crowd_until
        self.last = FlowReading(count, round(fast_fraction, 2), round(moving_fraction, 2), round(coherence, 2), crowd, kind or ("held" if crowd else ""))
        return self.last
