"""Read-only Ethernet pacing measurement; does not promote write capabilities."""
import math
import statistics
import time
from typing import Callable, Iterable

from .client import Corio2
from .errors import CorioError
from .fields import CONTEXT_FIELDS, GEOMETRY_FIELDS, IDENTITY_FIELDS


def benchmark_read_pacing(
    client: Corio2, *, gaps_ms: Iterable[float] = (250, 100, 50, 0),
    rounds: int = 2, report: Callable[[str], None] = lambda _: None,
) -> dict:
    """Try stable, known read selectors on one persistent connection.

    Measures per-call elapsed time INCLUDING configured inter-command pacing.
    Stop on first invalid/checksum frame, request error or unexpected state drift.
    No writes and no automatic retry; restore caller's configured gap.
    """
    gaps = list(gaps_ms)
    if (type(rounds) is not int or not 1 <= rounds <= 20 or not gaps
            or any(not math.isfinite(g) or not 0 <= g <= 1000 for g in gaps)):
        raise ValueError("Invalid benchmark rounds or gap")
    with client._operation:
        old_gap = client._gap
        stages = []
        reference = {}
        fastest = None
        try:
            # Read only static fields. Resolve source before fixed address reads.
            client._gap = gaps[0] / 1000
            source = client.read("window_source")
            names = (*IDENTITY_FIELDS, *CONTEXT_FIELDS, *GEOMETRY_FIELDS)
            if not 0x10 <= source <= 0x1F:
                raise ValueError("Benchmark requires RGB/DVI source")
            for gap in gaps:
                client._gap = gap / 1000
                samples = []
                invalid_before = client.invalid_frames
                report(f"Testing {gap:g} ms gap ({rounds * len(names)} reads)...")
                start = time.monotonic()
                try:
                    for _ in range(rounds):
                        for name in names:
                            t = time.monotonic()
                            value = client.read(name, source=source)
                            samples.append((time.monotonic() - t) * 1000)
                            if name == "window_source" and value != source:
                                raise ValueError("Source changed during benchmark")
                            if name in reference and reference[name] != value:
                                raise ValueError(f"Stable field {name} changed; result inconclusive")
                            reference[name] = value
                            if client.invalid_frames != invalid_before:
                                raise ValueError("Invalid/checksum frame observed")
                    stage = {"gap_ms": gap, "status": "passed", "reads": len(samples),
                             "elapsed_seconds": round(time.monotonic()-start, 3),
                             "mean_ms_per_read": round(statistics.mean(samples), 2),
                             "max_ms_per_read": round(max(samples), 2)}
                    fastest = gap if fastest is None else min(fastest, gap)
                    stages.append(stage)
                    report(f"Passed: {stage['elapsed_seconds']} s")
                except (CorioError, ValueError, OSError) as exc:
                    stages.append({"gap_ms": gap, "status": "stopped",
                                   "reads": len(samples), "error": str(exc)})
                    break
            return {"status": "passed" if len(stages) == len(gaps) and stages[-1]["status"] == "passed" else "stopped",
                    "fastest_successful_read_gap_ms": fastest, "stages": stages,
                    "write_pacing_validated": False,
                    "note": "Read-only benchmark; quicker write pacing must be tested separately"}
        finally:
            client._gap = old_gap
