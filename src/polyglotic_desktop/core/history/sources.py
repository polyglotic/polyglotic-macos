"""Facts used to describe an audio source in History."""

from __future__ import annotations

from dataclasses import dataclass

from .retention import AppCategory


@dataclass(frozen=True, slots=True)
class AppFacts:
    category: AppCategory
    names: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceFacts:
    app: AppFacts
    mine: bool = False
