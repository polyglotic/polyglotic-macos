"""Feature flags: the one module through which the app reads a flag
(polyglotic-hq ENGINEERING.md, "Feature flags"; decision 0263).

Every flag is declared here with an owner, an expiry date and its value
for everyone (`Flag.default`); `tests/releases/test_flags.py` fails once
one is past its expiry, so each is removed - or its code - in time. A
flag here is the app's own switch, the same for every learner: the
server's `welcome.features` sets none of them yet. When one needs a
rollout, its value comes from there through `set_value` at the start,
and nothing that reads it changes.

Off today: none. `FILL_THE_WIDTH` went with its code, the poured fill
(project 2405), and `SPOKEN_NUDGE` with the spoken nudge (2404).
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Flag:
    name: str
    description: str
    owner: str
    expires: date
    default: bool


DECLARED: tuple[Flag, ...] = ()


_values: dict[str, bool] = {}
"""The flags set for this run (`set_value`): none but in tests and the UI
lab, which show what's behind one."""


def on(flag: Flag) -> bool:
    """Whether `flag` is on in this app."""
    return _values.get(flag.name, flag.default)


def set_value(flag: Flag, value: bool | None) -> None:
    """`flag` on or off for this run; None: its default again."""
    if value is None:
        _values.pop(flag.name, None)
    else:
        _values[flag.name] = value
