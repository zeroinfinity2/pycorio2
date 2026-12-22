"""Software-defined CORIO profiles: capture, compare, plan and guarded application.

A profile is a named, versioned set of settings, not a hardware preset slot. It is
stored as portable JSON with raw protocol values, so it means the same thing on
any computer. Labels such as "720x240" are kept beside the values for people and
are never used to decide what to send.

- Capturing a profile only reads. Anything that could not be read is listed in the
  profile's ``omitted`` entries, never dropped silently.
- Applying a profile is not atomic. Settings are written one at a time in
  APPLY_ORDER, each verified by readback, and the run stops at the first result that
  is not confirmed, or at a setting that changed since the plan was made.
- After the last write the whole profile is read again. If anything moved or cannot be
  read, the outcome is unknown, although each write was confirmed when it was made.
- Before the first write, the current values are read into a recovery snapshot. A
  failed run reports what changed, what did not and what is uncertain, and offers a
  recovery plan. Nothing is restored automatically.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from typing import Callable, Mapping

from .errors import ConnectionLost, NotConnected, NotPermitted, ValidationError
from .protocol import Address
from .registry import REGISTRY, FunctionDef, Registry, Safety, Scope, source_code, source_label
from .session import Outcome, ReadStatus, Session
from .state import Capability, FieldState, FieldStatus


FORMAT = "rackio.corio.profile"
VERSION = 1

# Provisional order. Resolution and source come first because later scaling values
# can be limited against them; the aspect mode comes before the H and V levels it
# enables; positions come last. To be confirmed in acceptance stages C and D.
# Turning shrink off is the exception: plan() moves shrink_enable after the levels, and
# a change out of Advanced after that.
APPLY_ORDER = (
    "output_resolution", "output_image_type", "output_image_type_digital", "output_enable",
    "window_source", "window_enable", "rgb_input_type", "aspect_correct", "tl_left", "tl_top", "br_right",
    "br_bottom", "aspect_adjust", "aspect_change", "zoom", "zoom_h", "zoom_v", "shrink_enable", "shrink",
    "shrink_h", "shrink_v", "shrink_pos_h", "shrink_pos_v", "pan_h", "pan_v", "crop_h", "crop_v", "h_shift",
    "v_shift", "smoothing", "flicker_reduction", "flip", "temporal_interpolation",
)

OUTPUT_KEYS = ("output_resolution", "output_image_type")
WINDOW_KEYS = ("window_source", "aspect_adjust", "aspect_change", "zoom", "zoom_h", "zoom_v", "shrink_enable",
               "shrink", "shrink_h", "shrink_v", "shrink_pos_h", "shrink_pos_v", "pan_h", "pan_v", "h_shift",
               "v_shift", "smoothing", "flicker_reduction")
SOURCE_KEYS = ("aspect_correct",)
ADVANCED_ONLY = ("zoom_h", "zoom_v", "shrink_h", "shrink_v")
SHRINK_LEVELS = ("shrink", "shrink_h", "shrink_v")
# The bench turned shrink on and off only in Advanced with both levels at 100 %.
SHRINK_TOGGLE = {"aspect_adjust": 1, "shrink_h": 100, "shrink_v": 100}


@dataclass(frozen=True)
class Setting:
    """One value in a profile. Exactly the address fields its scope needs are set."""

    key: str
    value: int
    window: str | None = None
    output: int | None = None
    source: int | None = None
    label: str = ""

    def definition(self, registry: Registry = REGISTRY) -> FunctionDef:
        return registry.get(self.key)

    def address(self, registry: Registry = REGISTRY) -> Address:
        definition = self.definition(registry)
        options = {}
        if self.window is not None:
            options["window"] = self.window
        if self.output is not None:
            options["output"] = self.output
        if self.source is not None:
            options["source"] = self.source
        return definition.address(**options)

    def where(self) -> str:
        parts = []
        if self.output is not None:
            parts.append(f"output {self.output}")
        if self.window is not None:
            parts.append(f"window {self.window}")
        if self.source is not None:
            parts.append(source_label(self.source))
        return " ".join(parts)

    def to_json(self) -> dict:
        data = {"key": self.key, "value": self.value}
        for name in ("window", "output"):
            if getattr(self, name) is not None:
                data[name] = getattr(self, name)
        if self.source is not None:
            data["source"] = source_label(self.source)
        if self.label:
            data["label"] = self.label
        return data

    @classmethod
    def from_json(cls, data: Mapping, registry: Registry = REGISTRY) -> "Setting":
        if not isinstance(data, Mapping):
            raise ValidationError("each setting must be an object")
        unknown = set(data) - {"key", "value", "window", "output", "source", "label"}
        if unknown:
            raise ValidationError(f"unknown setting fields {sorted(unknown)}")
        key = data.get("key")
        value = data.get("value")
        if not isinstance(key, str) or type(value) is not int:
            raise ValidationError("a setting needs a string key and an integer value")
        definition = registry.get(key)
        window, output, source = data.get("window"), data.get("output"), data.get("source")
        if definition.scope is Scope.WINDOW:
            window = window or "A"
            output = output or 1
        elif definition.scope is Scope.OUTPUT:
            output = output or 1
        elif definition.scope is Scope.SOURCE:
            if source is None:
                raise ValidationError(f"{key} needs a source")
            source = source_code(source)
        if definition.scope is not Scope.WINDOW and window is not None:
            raise ValidationError(f"{key} does not take a window")
        if definition.scope is not Scope.SOURCE and source is not None:
            raise ValidationError(f"{key} does not take a source")
        label = data.get("label", "")
        if not isinstance(label, str):
            raise ValidationError("label must be text")
        setting = cls(key, value, window if window is None else str(window).upper(), output, source, label)
        setting.address(registry)
        return setting


@dataclass(frozen=True)
class Omission:
    key: str
    where: str
    reason: str


@dataclass(frozen=True)
class Profile:
    name: str
    settings: tuple[Setting, ...]
    prerequisites: tuple[Setting, ...] = ()
    omitted: tuple[Omission, ...] = ()
    model: str = "C2-6104A"
    firmware: int | None = None
    created: str = ""
    notes: str = ""

    def to_json(self) -> dict:
        return {
            "format": FORMAT, "version": VERSION, "name": self.name, "model": self.model,
            "firmware": self.firmware, "created": self.created, "notes": self.notes,
            "prerequisites": [item.to_json() for item in self.prerequisites],
            "settings": [item.to_json() for item in self.settings],
            "omitted": [asdict(item) for item in self.omitted],
        }

    def dumps(self) -> str:
        return json.dumps(self.to_json(), indent=2) + "\n"

    @classmethod
    def from_json(cls, data: Mapping, registry: Registry = REGISTRY) -> "Profile":
        if not isinstance(data, Mapping) or data.get("format") != FORMAT:
            raise ValidationError("not a RackIO CORIO profile")
        if data.get("version") != VERSION:
            raise ValidationError(f"unsupported profile version {data.get('version')!r}")
        unknown = set(data) - {"format", "version", "name", "model", "firmware", "created", "notes",
                               "prerequisites", "settings", "omitted"}
        if unknown:
            raise ValidationError(f"unknown profile fields {sorted(unknown)}")
        name = data.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValidationError("a profile needs a name of 1-80 characters")
        settings = tuple(Setting.from_json(item, registry) for item in data.get("settings") or ())
        prerequisites = tuple(Setting.from_json(item, registry) for item in data.get("prerequisites") or ())
        omitted = []
        for item in data.get("omitted") or ():
            if not isinstance(item, Mapping) or set(item) != {"key", "where", "reason"}:
                raise ValidationError("bad omitted entry")
            omitted.append(Omission(str(item["key"]), str(item["where"]), str(item["reason"])))
        addresses = [item.address(registry) for item in settings]
        if len(set(addresses)) != len(addresses):
            raise ValidationError("a profile sets the same setting twice")
        firmware = data.get("firmware")
        if firmware is not None and type(firmware) is not int:
            raise ValidationError("firmware must be an integer or null")
        return cls(name.strip(), settings, prerequisites, tuple(omitted), str(data.get("model") or "C2-6104A"),
                   firmware, str(data.get("created") or ""), str(data.get("notes") or ""))

    @classmethod
    def loads(cls, text: str, registry: Registry = REGISTRY) -> "Profile":
        try:
            data = json.loads(text)
        except ValueError as error:
            raise ValidationError(f"profile is not valid JSON: {error}") from None
        return cls.from_json(data, registry)


# Capture ----------------------------------------------------------------------

def capture(session: Session, name: str, *, window: str = "A", output: int = 1, notes: str = "",
            registry: Registry = REGISTRY) -> Profile:
    """Read the current settings into a profile. Sends read requests only."""
    settings: list[Setting] = []
    omitted: list[Omission] = []

    def take(key, **options):
        definition = registry.get(key)
        result = session.read_address(definition.address(**options))
        setting = Setting(key, result.value if result.ok else 0, options.get("window"), options.get("output"),
                          source_code(options["source"]) if "source" in options else None)
        if result.ok:
            labelled = Setting(setting.key, result.value, setting.window, setting.output, setting.source,
                               definition.describe(result.value) if definition.enum or definition.kind.value in
                               ("boolean", "source") else "")
            return labelled
        omitted.append(Omission(key, setting.where(), result.status.value + (f": {result.detail}"
                                                                              if result.detail else "")))
        return None

    for key in OUTPUT_KEYS:
        item = take(key, output=output)
        if item:
            settings.append(item)
    source = None
    for key in WINDOW_KEYS:
        item = take(key, window=window, output=output)
        if item:
            settings.append(item)
            if key == "window_source":
                source = item.value
    for key in SOURCE_KEYS:
        if source is None:
            omitted.append(Omission(key, f"source of window {window}", "window source unknown"))
            continue
        item = take(key, source=source)
        if item:
            settings.append(item)
    prerequisites = []
    item = take("source_resolution", window=window, output=output)
    if item:
        prerequisites.append(Setting(item.key, item.value, item.window, item.output, None,
                                     "input timing detected when captured"))
    firmware = session.read("firmware_version")
    return Profile(name, tuple(settings), tuple(prerequisites), tuple(omitted),
                   firmware=firmware.value if firmware.ok else None,
                   created=time.strftime("%Y-%m-%dT%H:%M:%S%z"), notes=notes)


# Validation, comparison and planning -----------------------------------------------

class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class Problem:
    severity: Severity
    key: str
    message: str


def validate(profile: Profile, *, capabilities: Mapping[Address, Capability] | None = None,
             registry: Registry = REGISTRY) -> list[Problem]:
    problems = []
    for setting in profile.settings:
        definition = registry.get(setting.key)
        if not definition.writable:
            problems.append(Problem(Severity.ERROR, setting.key, "read only; cannot be applied"))
            continue
        if definition.safety >= Safety.PERSISTENT:
            problems.append(Problem(Severity.ERROR, setting.key, "blocked: never written by this driver"))
            continue
        if definition.safety in (Safety.ACTION, Safety.SELECTOR):
            problems.append(Problem(Severity.ERROR, setting.key, "actions and selectors are not profile settings"))
            continue
        if setting.key not in APPLY_ORDER:
            problems.append(Problem(Severity.ERROR, setting.key, "no application order is defined"))
            continue
        try:
            definition.check(setting.value)
        except ValidationError as error:
            problems.append(Problem(Severity.ERROR, setting.key, str(error)))
        if capabilities is not None:
            capability = capabilities.get(setting.address(registry), Capability.UNTESTED)
            if capability in (Capability.REJECTED, Capability.NO_REPLY):
                problems.append(Problem(Severity.ERROR, setting.key, f"the device reported {capability.value}"))
    keys = {item.key for item in profile.settings}
    advanced = next((item.value for item in profile.settings if item.key == "aspect_adjust"), None)
    for key in ADVANCED_ONLY:
        if key in keys and advanced != 1:
            problems.append(Problem(Severity.WARNING, key,
                                    "used only in Advanced aspect adjust mode, which the profile does not set"))
    for setting in profile.settings:
        if setting.key in SHRINK_LEVELS and setting.value != 100 and _sibling(
                profile, setting, "shrink_enable") != 1:
            problems.append(Problem(Severity.WARNING, setting.key,
                                    "reads back but does not change the picture unless shrink_enable is on, "
                                    "which the profile does not set"))
    for item in profile.omitted:
        problems.append(Problem(Severity.WARNING, item.key, f"not captured ({item.reason})"))
    return problems


def _same_window(one: Setting, other: Setting) -> bool:
    return (one.window, one.output) == (other.window, other.output)


def _sibling(profile: Profile, setting: Setting, key: str) -> int | None:
    """The profile's value for another setting of the same window and output, if it has one."""
    return next((item.value for item in profile.settings
                 if item.key == key and _same_window(item, setting)), None)


class Match(str, Enum):
    MATCH = "match"
    DIFFERENT = "different"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Comparison:
    setting: Setting
    current: int | None
    status: Match
    detail: str = ""


def compare(profile: Profile, current: Mapping[Address, FieldState], *, registry: Registry = REGISTRY
            ) -> list[Comparison]:
    """Compare a profile with reported state. Stale or unknown fields are UNKNOWN, not different."""
    results = []
    for setting in (*profile.prerequisites, *profile.settings):
        state = current.get(setting.address(registry))
        if state is None or state.status is not FieldStatus.KNOWN:
            status = state.status.value if state else "not read"
            results.append(Comparison(setting, None, Match.UNKNOWN, status))
        else:
            results.append(Comparison(setting, state.value,
                                      Match.MATCH if state.value == setting.value else Match.DIFFERENT))
    return results


def read_current(session: Session, profile: Profile, *, registry: Registry = REGISTRY
                 ) -> dict[Address, FieldState]:
    """Read every field a profile names, and those its shrink order depends on, fresh. Read only."""
    addresses = [setting.address(registry) for setting in (*profile.prerequisites, *profile.settings)]
    for setting in profile.settings:
        if setting.key == "shrink_enable":
            addresses.extend(registry.get(key).address(**_options(setting)) for key in SHRINK_TOGGLE)
    for address in dict.fromkeys(addresses):
        session.read_address(address)
    return session.cache.snapshot()


@dataclass(frozen=True)
class Step:
    setting: Setting
    current: int | None
    high_impact: bool


@dataclass(frozen=True)
class Plan:
    profile: Profile
    steps: tuple[Step, ...]
    unchanged: tuple[Setting, ...]
    prerequisites: tuple[Comparison, ...]
    problems: tuple[Problem, ...]
    requires: tuple[Setting, ...] = ()   # Must still hold when applied, for the shrink order.

    @property
    def blocked(self) -> bool:
        return any(problem.severity is Severity.ERROR for problem in self.problems) or any(
            check.status is not Match.MATCH for check in self.prerequisites)

    @property
    def high_impact(self) -> bool:
        return any(step.high_impact for step in self.steps)


def plan(profile: Profile, current: Mapping[Address, FieldState], *,
         capabilities: Mapping[Address, Capability] | None = None, registry: Registry = REGISTRY) -> Plan:
    """A dry run: the ordered writes needed to reach the profile. Sends nothing."""
    problems = validate(profile, capabilities=capabilities, registry=registry)
    comparisons = {(item.setting.key, item.setting.address(registry)): item
                   for item in compare(profile, current, registry=registry)}
    prerequisites = tuple(comparisons[(item.key, item.address(registry))] for item in profile.prerequisites)
    for check in prerequisites:
        if check.status is not Match.MATCH:
            problems.append(Problem(Severity.ERROR, check.setting.key,
                                    f"prerequisite {check.status.value}: expected {check.setting.value}, "
                                    f"reported {check.current if check.current is not None else check.detail}"))
    rank = {key: index for index, key in enumerate(APPLY_ORDER)}
    requires: list[Setting] = []
    last: dict[Setting, float] = {}
    for setting in profile.settings:
        if setting.key == "shrink_enable":
            before = comparisons[(setting.key, setting.address(registry))]
            if before.status is not Match.MATCH:
                needs, found = _shrink_toggle(profile, setting, before, current, registry)
                requires.extend(needs)
                problems.extend(found)
                if setting.value == 0:
                    after = max(rank[key] for key in SHRINK_LEVELS)
                    last[setting] = after + 0.1
                    last.update({item: after + 0.2 for item in profile.settings if item.key == "aspect_adjust"
                                 and item.value != 1 and _same_window(item, setting)})

    def order(setting: Setting) -> float:
        return last.get(setting, rank.get(setting.key, len(rank)))

    steps, unchanged = [], []
    for setting in sorted(profile.settings, key=order):
        comparison = comparisons[(setting.key, setting.address(registry))]
        if comparison.status is Match.MATCH:
            unchanged.append(setting)
        else:
            steps.append(Step(setting, comparison.current, setting.definition(registry).high_impact))
    return Plan(profile, tuple(steps), tuple(unchanged), prerequisites, tuple(problems), tuple(requires))


def _shrink_toggle(profile: Profile, setting: Setting, before: Comparison, current: Mapping[Address, FieldState],
                   registry: Registry) -> tuple[list[Setting], list[Problem]]:
    """What must hold when shrink_enable changes, and why the change is refused if it does not.

    Turning on writes shrink_enable first, so the levels must be at 100 % already.
    Turning off writes it after the levels, so those the profile sets count, and the rest must be there
    already. A change out of Advanced waits until shrink is off.
    """
    if before.current is None:
        return [], [Problem(Severity.ERROR, setting.key, f"cannot order the change: {before.detail}")]
    requires, problems = [], []
    for key, needed in SHRINK_TOGGLE.items():
        planned = _sibling(profile, setting, key) if setting.value == 0 or key == "aspect_adjust" else None
        if setting.value == 0 and key == "aspect_adjust" and planned != needed:
            planned = None
        value = planned
        if planned is None:
            state = current.get(registry.get(key).address(**_options(setting)))
            value = state.value if state is not None and state.status is FieldStatus.KNOWN else None
            requires.append(Setting(key, needed, setting.window, setting.output))
        if value != needed:
            problems.append(Problem(
                Severity.ERROR, setting.key,
                f"turning shrink {'on' if setting.value else 'off'} is tried only with {key} at {needed}; "
                f"it {'was not read' if value is None else f'would be {value}'}"))
    return requires, problems


# Application -----------------------------------------------------------------------

class StepStatus(str, Enum):
    CONFIRMED = "confirmed"
    ALREADY = "already"            # Already at the target when checked just before writing.
    CLAMPED = "clamped"
    REJECTED = "rejected"
    UNKNOWN = "unknown"
    CHANGED = "changed"            # Changed since the plan; not written.
    NOT_ATTEMPTED = "not_attempted"


@dataclass(frozen=True)
class StepReport:
    setting: Setting
    status: StepStatus
    before: int | None = None
    after: int | None = None
    detail: str = ""


@dataclass(frozen=True)
class ApplyReport:
    profile: str
    outcome: Outcome
    steps: tuple[StepReport, ...]
    recovery: Profile | None = None
    detail: str = ""
    moved: tuple[StepReport, ...] = ()   # Not at the profile's value when read again at the end.

    @property
    def changed(self) -> tuple[StepReport, ...]:
        return tuple(step for step in self.steps if step.status in (StepStatus.CONFIRMED, StepStatus.CLAMPED))

    @property
    def uncertain(self) -> tuple[StepReport, ...]:
        return tuple(step for step in self.steps if step.status is StepStatus.UNKNOWN)

    @property
    def unchanged(self) -> tuple[StepReport, ...]:
        return tuple(step for step in self.steps if step.status in (
            StepStatus.ALREADY, StepStatus.REJECTED, StepStatus.CHANGED, StepStatus.NOT_ATTEMPTED))


def apply(session: Session, prepared: Plan, *, registry: Registry = REGISTRY,
          keep_recovery: Callable[[Profile], object] | None = None) -> ApplyReport:
    """Apply a plan, verifying each write and stopping at the first unexpected result.

    The session's write policy must allow the writes. Raises nothing for device
    outcomes; they are in the report. keep_recovery, when given, is called with the
    recovery snapshot before the first write, for example to save it to a file; if it
    raises, nothing is written.
    """
    name = prepared.profile.name
    pending = [StepReport(step.setting, StepStatus.NOT_ATTEMPTED, step.current) for step in prepared.steps]
    if prepared.blocked:
        return ApplyReport(name, Outcome.NOT_SENT, tuple(pending), detail="the plan has errors")
    for step in prepared.steps:
        reason = session.policy.refusal(step.setting.definition(registry))
        if reason is not None:
            return ApplyReport(name, Outcome.NOT_SENT, tuple(pending), detail=reason)
    refusal = session.identity_refusal() if prepared.steps else None
    if refusal is not None:
        return ApplyReport(name, Outcome.NOT_SENT, tuple(pending), detail=refusal)

    # Prerequisites, read fresh.
    for check in prepared.prerequisites:
        result = session.read_address(check.setting.address(registry))
        if not result.ok or result.value != check.setting.value:
            return ApplyReport(name, Outcome.NOT_SENT, tuple(pending),
                               detail=f"prerequisite {check.setting.key} is "
                                      f"{result.value if result.ok else result.status.value}, "
                                      f"expected {check.setting.value}")

    for setting in (*prepared.unchanged, *prepared.requires):
        result = session.read_address(setting.address(registry))
        if not result.ok or result.value != setting.value:
            return ApplyReport(name, Outcome.NOT_SENT, tuple(pending),
                               detail=f"{setting.key} no longer matches the plan; make a fresh plan")

    # Check every planned change while reading the recovery snapshot, before writing anything.
    recovery = []
    for index, step in enumerate(prepared.steps):
        result = session.read_address(step.setting.address(registry))
        if not result.ok:
            return ApplyReport(name, Outcome.NOT_SENT, tuple(pending),
                               detail=f"cannot read {step.setting.key} for the recovery snapshot")
        if step.current is not None and result.value not in (step.current, step.setting.value):
            pending[index] = StepReport(step.setting, StepStatus.CHANGED, result.value, result.value,
                                        f"was {step.current} when planned, now {result.value}")
            return ApplyReport(name, Outcome.NOT_SENT, tuple(pending),
                               detail=f"{step.setting.key} changed since the plan was made")
        recovery.append(Setting(step.setting.key, result.value, step.setting.window, step.setting.output,
                                step.setting.source))
    snapshot = Profile(f"Recovery before {name}"[:80], tuple(recovery), created=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                       notes="Values read immediately before applying a profile. Apply only with approval.")
    if keep_recovery is not None:
        try:
            keep_recovery(snapshot)
        except Exception as error:  # noqa: BLE001 - reported, and nothing is written
            return ApplyReport(name, Outcome.NOT_SENT, tuple(pending), snapshot,
                               f"the recovery snapshot could not be kept: {error}")

    reports: list[StepReport] = []
    outcome = Outcome.CONFIRMED
    detail = ""
    for step, before in zip(prepared.steps, recovery):
        setting = step.setting
        if before.value == setting.value:
            reports.append(StepReport(setting, StepStatus.ALREADY, before.value, before.value))
            continue
        try:
            result = session.write(setting.key, setting.value, **_options(setting))
        except (NotPermitted, ValidationError) as error:
            reports.append(StepReport(setting, StepStatus.NOT_ATTEMPTED, before.value, None, str(error)))
            outcome, detail = Outcome.NOT_SENT, str(error)
            break
        status = {Outcome.CONFIRMED: StepStatus.CONFIRMED, Outcome.CLAMPED: StepStatus.CLAMPED,
                  Outcome.REJECTED: StepStatus.REJECTED, Outcome.NOT_SENT: StepStatus.NOT_ATTEMPTED
                  }.get(result.outcome, StepStatus.UNKNOWN)
        reports.append(StepReport(setting, status, before.value, result.final, result.detail))
        if status is not StepStatus.CONFIRMED:
            outcome, detail = result.outcome, f"stopped at {setting.key}: {result.outcome.value}"
            break
    reports.extend(StepReport(step.setting, StepStatus.NOT_ATTEMPTED, step.current)
                   for step in prepared.steps[len(reports):])
    changed = any(item.status in (StepStatus.CONFIRMED, StepStatus.CLAMPED, StepStatus.UNKNOWN)
                  for item in reports)
    if outcome is not Outcome.CONFIRMED and changed and any(
            item.status is StepStatus.CONFIRMED for item in reports):
        outcome = Outcome.PARTIAL
    moved: tuple[StepReport, ...] = ()
    if outcome is Outcome.CONFIRMED and changed:
        moved = _moved(session, prepared.profile, registry)
        if moved:
            found = {item.setting: item for item in moved}
            reports = [replace(item, status=StepStatus.UNKNOWN, after=found[item.setting].after,
                               detail=found[item.setting].detail) if item.setting in found else item
                       for item in reports]
            outcome = Outcome.UNKNOWN
            detail = "after the last write: " + "; ".join(f"{item.setting.key} {item.detail}" for item in moved)
    return ApplyReport(name, outcome, tuple(reports), snapshot, detail, moved)


def _moved(session: Session, profile: Profile, registry: Registry) -> tuple[StepReport, ...]:
    """Read the whole profile again and report every setting that is not at its value."""
    moved = []
    for setting in profile.settings:
        try:
            result = session.read_address(setting.address(registry))
        except (ConnectionLost, NotConnected) as error:
            moved.append(StepReport(setting, StepStatus.UNKNOWN, setting.value, None, f"was not read ({error})"))
            continue
        if not result.ok:
            detail = f"was not read ({result.status.value})"
        elif result.value != setting.value:
            detail = f"is {result.value}, expected {setting.value}"
        else:
            continue
        moved.append(StepReport(setting, StepStatus.UNKNOWN, setting.value, result.value, detail))
    return tuple(moved)


def _options(setting: Setting) -> dict:
    options = {}
    if setting.window is not None:
        options["window"] = setting.window
    if setting.output is not None:
        options["output"] = setting.output
    if setting.source is not None:
        options["source"] = setting.source
    return options


def recovery_plan(report: ApplyReport, current: Mapping[Address, FieldState], *,
                  registry: Registry = REGISTRY) -> Plan | None:
    """A plan back to the recovery snapshot for what changed or is uncertain. Never executed here."""
    if report.recovery is None:
        return None
    touched = {(item.setting.key, item.setting.address(registry)) for item in report.steps
               if item.status in (StepStatus.CONFIRMED, StepStatus.CLAMPED, StepStatus.UNKNOWN)}
    settings = tuple(item for item in report.recovery.settings if (item.key, item.address(registry)) in touched)
    # A setting that moved without being written was at the profile's value before.
    saved = {(item.key, item.address(registry)) for item in report.recovery.settings}
    settings += tuple(item.setting for item in report.moved
                      if (item.setting.key, item.setting.address(registry)) not in saved)
    if not settings:
        return None
    profile = Profile(report.recovery.name, settings, created=report.recovery.created, notes=report.recovery.notes)
    return plan(profile, current, registry=registry)
