"""Read-only access to the CORIO resolution database.

The protocol reads a timing entry through a selector: write "image to adjust"
(0x081) with the entry number, then read the timing functions. The manual says
timing changes take effect immediately and are stored in non-volatile memory, and
that the selector is shared with the front-panel menu. So:

- reading entries is a selector write, allowed only when the write policy permits
  selectors, and the original selector value is restored afterwards;
- timing functions are PROTECTED in the registry and are never written;
- the read stops if anything else changes the selector meanwhile.

The protocol carries no resolution names. Labels here are derived from the timing
values and marked as derived. Custom entries cannot be told from factory ones by
protocol alone; compare exports against a known baseline instead.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Iterable, Mapping

from .errors import NotPermitted, ValidationError
from .registry import REGISTRY, TIMING_KEYS, Registry
from .session import Outcome, Session


FORMAT = "rackio.corio.resolutions"
VERSION = 1


@dataclass(frozen=True)
class Entry:
    id: int
    timings: dict[str, int]

    @property
    def fingerprint(self) -> str:
        text = ",".join(f"{key}={self.timings.get(key)}" for key in TIMING_KEYS)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    @property
    def label(self) -> str:
        """A label derived from the timings, such as 720x240p 60.05Hz."""
        t = self.timings
        try:
            interlaced = bool(t["interlaced"])
            hfreq = t["h_freq_fine"] or t["h_freq_coarse"]
            lines = t["lines_per_frame"]
            refresh = hfreq / lines * (2 if interlaced else 1)
            return f"{t['h_active']}x{t['v_active']}{'i' if interlaced else 'p'} {refresh:.2f}Hz"
        except (KeyError, TypeError, ZeroDivisionError):
            return "incomplete"


@dataclass(frozen=True)
class Export:
    entries: tuple[Entry, ...]
    count: int | None
    firmware: int | None
    captured: str
    missing: tuple[int, ...] = ()
    selector_restored: bool = True
    notes: str = ""

    def to_json(self) -> dict:
        return {
            "format": FORMAT, "version": VERSION, "captured": self.captured, "firmware": self.firmware,
            "count": self.count, "selector_restored": self.selector_restored, "notes": self.notes,
            "missing": list(self.missing),
            "entries": [{"id": item.id, "label_derived": item.label, "fingerprint": item.fingerprint,
                         "timings": item.timings} for item in self.entries],
        }

    def dumps(self) -> str:
        return json.dumps(self.to_json(), indent=2) + "\n"

    @classmethod
    def loads(cls, text: str) -> "Export":
        data = json.loads(text)
        if not isinstance(data, Mapping) or data.get("format") != FORMAT or data.get("version") != VERSION:
            raise ValidationError("not a RackIO CORIO resolution export")
        entries = []
        for item in data.get("entries") or ():
            timings = item.get("timings")
            if type(item.get("id")) is not int or not isinstance(timings, Mapping) or set(timings) - set(TIMING_KEYS):
                raise ValidationError("bad resolution entry")
            entries.append(Entry(item["id"], {key: int(value) for key, value in timings.items()}))
        return cls(tuple(entries), data.get("count"), data.get("firmware"), str(data.get("captured", "")),
                   tuple(data.get("missing") or ()), bool(data.get("selector_restored", True)),
                   str(data.get("notes", "")))


class Interrupted(Exception):
    """The read stopped part way; the partial export is attached."""

    def __init__(self, message: str, export: Export):
        super().__init__(message)
        self.export = export


def count(session: Session) -> int | None:
    result = session.read("resolution_count")
    return result.value if result.ok else None


def read_database(session: Session, ids: Iterable[int] | None = None, *, registry: Registry = REGISTRY) -> Export:
    """Read timing entries through the selector and restore it. Raises Interrupted on any doubt."""
    selector = registry.get("image_to_adjust")
    reason = session.policy.refusal(selector)
    if reason is not None:
        raise NotPermitted(f"reading the resolution database changes the shared selector: {reason}")
    total = count(session)
    if ids is None:
        if total is None:
            message = "cannot read the resolution count; nothing was changed"
            raise Interrupted(message, Export((), None, None, _now(), notes=message))
        targets = list(range(1, total + 1))
    else:
        targets = list(ids)
    for target in targets:
        selector.check(target)
    firmware = session.read("firmware_version")
    if not targets:
        return Export((), total, firmware.value if firmware.ok else None, _now())
    address = selector.address()
    original = session.read_address(address)
    if not original.ok:
        raise Interrupted("cannot read the current selector; nothing was changed",
                          Export((), total, firmware.value if firmware.ok else None, _now(),
                                 notes="selector unreadable"))
    entries: list[Entry] = []
    missing: list[int] = []
    failure = ""
    watched = session.unsolicited[address]
    try:
        for target in targets:
            result = session.write(selector, target)
            if result.outcome in (Outcome.REJECTED, Outcome.CLAMPED):
                missing.append(target)
                continue
            if result.outcome is not Outcome.CONFIRMED:
                failure = f"selector write for entry {target} was {result.outcome.value}"
                break
            timings = {}
            for key in TIMING_KEYS:
                read = session.read(key)
                if not read.ok:
                    failure = f"entry {target}: {key} {read.status.value}"
                    break
                timings[key] = read.value
            if session.unsolicited[address] != watched:
                failure = "the selector was changed by someone else during the read"
                break
            if failure:
                break
            entries.append(Entry(target, timings))
    finally:
        # If someone else moved the selector, leave their choice alone.
        interfered = session.unsolicited[address] != watched
        restored = (session.write(selector, original.value)
                    if session.is_open and not interfered else None)
    restored_ok = restored is not None and restored.outcome is Outcome.CONFIRMED
    if interfered:
        failure = "the selector was changed by someone else during the read"
        note = f"selector left as the other user set it; it was {original.value} before the read"
    else:
        note = "" if restored_ok else f"selector not restored to {original.value}"
    export = Export(tuple(entries), total, firmware.value if firmware.ok else None, _now(), tuple(missing),
                    restored_ok, note)
    if failure or not restored_ok:
        raise Interrupted(failure or export.notes, export)
    return export


@dataclass(frozen=True)
class Difference:
    id: int
    change: str                 # added, removed or changed
    fields: tuple[str, ...] = ()


def diff(before: Export, after: Export) -> list[Difference]:
    old = {item.id: item for item in before.entries}
    new = {item.id: item for item in after.entries}
    result = []
    for key in sorted(old.keys() | new.keys()):
        if key not in new:
            result.append(Difference(key, "removed"))
        elif key not in old:
            result.append(Difference(key, "added"))
        elif old[key].timings != new[key].timings:
            changed = tuple(name for name in TIMING_KEYS if old[key].timings.get(name) != new[key].timings.get(name))
            result.append(Difference(key, "changed", changed))
    return result


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
