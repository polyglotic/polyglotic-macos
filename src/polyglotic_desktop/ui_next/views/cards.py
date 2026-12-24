"""Caption glides and card depth settings.

`Glide` models a critically damped spring (decision 0307). Its state
is an offset from the layout position, so another update can change
the destination without resetting the velocity.

The reading rules still check card depth settings (decision 0260).
"""

import math

from polyglotic_desktop.core.shared.tunables import tunable

TO_SPARE = 1.15
"""How much wider than the server's unseen translation a line allows for:
the finished one is often longer."""
CARD = "card:"
"""The caption id prefix the card stack's cards had: none is made now."""


class Glide:
    """The view's one motion: how far below its place it is drawn (`px`),
    following a critically damped spring to rest. A push while it moves
    adds to how far it has to go and keeps its speed, so a burst of lines
    is one glide; from rest it starts gently; it never passes its place,
    so nothing comes back. Scrolling back, it is drawn above its place
    (`px` negative) and comes down to it the same way."""

    def __init__(self, omega: float = 8.0) -> None:
        self.omega = omega
        """A step is within 2 % of its place after about 5.8 / omega
        seconds (8: 0.7 s, most of the way in 0.4: slow and smooth)."""
        self.px = 0.0
        self.speed = 0.0
        self._w = omega
        self._at: float | None = None
        self._limit = GLIDE_FASTEST.value
        self._hurried = False
        self._finish_by: float | None = None

    def push(
        self,
        now: float,
        px: float,
        most: float | None = None,
        *,
        travel_share: float = 1.0,
        rounding_speed: float = 0.0,
    ) -> None:
        """The stack's place rose `px`: that much further to go - never
        more than `most` in all: a burst of cards isn't followed from
        below the window."""
        self.to(now)
        self.px += px
        if most is not None and abs(self.px) > most:
            self.px = math.copysign(most, self.px)
        # From rest, the spring's peak speed is distance * w / e. At the
        # speed limit, distance * w <= 2 * limit keeps it from accelerating
        # further. Interpolate between those bounds for the speed it kept.
        # A row closing an entry gap travels further than the stack.
        limit = (GLIDE_FASTEST.value - rounding_speed) / travel_share
        if self._finish_by is None:
            self.speed = max(-limit, min(limit, self.speed))
        self._limit = limit
        spare = max(0.0, limit - abs(self.speed))
        distance = max(1.0, abs(self.px))
        max_rate = (2.0 * limit + (math.e - 2.0) * spare) / distance
        self._w = min(self.omega, max_rate)

    @property
    def catching_up(self) -> bool:
        return self._finish_by is not None

    def hurry(
        self, now: float, *, on: bool = True, finish_by: float | None = None
    ) -> None:
        """Keep the glide moving while a new row is waiting. Accelerate if
        the current pace cannot clear the backlog by its paint deadline."""
        if on != self._hurried or finish_by != self._finish_by:
            self.to(now)
            self._hurried = on and bool(self.px)
            self._finish_by = finish_by if self._hurried else None
            if not on and self.px:
                ease = min(self._limit, self._w * abs(self.px))
                self.speed = -math.copysign(ease, self.px)

    def to(self, now: float) -> float:
        """The spring at `now`: how far below its place the stack is."""
        dt = 0.0 if self._at is None else max(0.0, now - self._at)
        self._at = now
        if dt and self._hurried:
            distance = abs(self.px)
            direction = math.copysign(1.0, self.px)
            speed = self._limit
            acceleration = 0.0
            if self._finish_by is not None:
                speed = max(speed, -direction * self.speed)
                remaining = max(dt, self._finish_by - (now - dt))
                # d = v*t + a*t?/2. Keep the carried speed as new text arrives.
                acceleration = max(
                    0.0, 2.0 * (distance - speed * remaining) / remaining**2
                )
            step = min(distance, (speed + 0.5 * acceleration * dt) * dt)
            self.px -= direction * step
            self.speed = -direction * (speed + acceleration * dt) if self.px else 0.0
            if not self.px:
                self._hurried = False
                self._finish_by = None
        elif dt and (self.px or self.speed):
            w = self._w
            decay = math.exp(-w * dt)
            a = self.speed + w * self.px
            was = self.px
            self.px, self.speed = (
                (self.px + a * dt) * decay,
                (self.speed - w * a * dt) * decay,
            )
            passed = was * self.px < 0.0
            if passed or (abs(self.px) < 0.25 and abs(self.speed) < 2.0):
                self.px = self.speed = 0.0
        return self.px

    def moving(self, now: float) -> bool:
        return self.to(now) != 0.0

    def clone(self) -> "Glide":
        """Return a shallow copy without generic ``copy.copy`` overhead."""
        cloned = object.__new__(type(self))
        cloned.omega = self.omega
        cloned.px = self.px
        cloned.speed = self.speed
        cloned._w = self._w
        cloned._at = self._at
        cloned._limit = self._limit
        cloned._hurried = self._hurried
        cloned._finish_by = self._finish_by
        return cloned

    def stop(self) -> None:
        self.px = self.speed = 0.0
        self._hurried = False
        self._finish_by = None


GLIDE_FASTEST = tunable(
    "cards.glide_fastest",
    300.0,
    "pixels/s",
    (100.0, 600.0),
    source="552 card stack; 583 depth",
)
"""Px a second for ordinary glides. Overdue live rows can speed up the glide."""

DEPTH_SCALES = tunable(
    "cards.depth_scales",
    (1.0, 0.9, 0.8),
    "fraction",
    (0.8, 1.0),
    source="552 card stack; 583 depth",
)
"""Relative text sizes from newest to oldest.

Lay out each card at its own size to keep the glyphs sharp.
Reading rules require at least 80% of the original height and
60% of the ink.
"""
DEPTH_INK = tunable(
    "cards.depth_ink",
    (1.0, 0.86, 0.74),
    "fraction",
    (0.6, 1.0),
    source="552 card stack; 583 depth",
)
"""How much of its colour each step keeps, the rest mixed towards what is
behind its letters (`caption_window.receded_ink`): never under 4.5:1."""
