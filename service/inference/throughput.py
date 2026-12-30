"""How fast this Mac runs the local model, so time budgets fit the chip.

Harbor's fixed deadlines were tuned on an M5 Pro (about 3,000 prompt tokens/s
read and 95 tokens/s written with Gemma-Wisp). A base M1 reads about ten times
slower and writes about four times slower, so a budget that leaves room on the
M5 Pro can expire on every call there, and "try again" cannot help.

This module gives each caller an estimate of how long a local call takes on
this Mac:

- a static performance class from the chip name (`machdep.cpu.brand_string`),
  set from memory bandwidth and GPU size, cautious when the chip is unknown;
- refined at run time by `observe()`: each finished local call's real wall
  time against its estimate moves a slowdown factor (bounded, smoothed), so a
  Mac that is busier or slower than its class says gets longer budgets.

`local_timeout()` never returns less than the caller's fixed budget, so on an
M5 Pro behaviour is unchanged; it only grows a budget the work needs. Under
cloud-everything mode it defers to `remote_policy.cloud_call_timeout`.

Set HARBOR_PERF_CLASS (for example "m1", "m4_pro", "m5_pro") to force a class
in tests or on a Mac whose name is not recognised.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from dataclasses import dataclass

from .inference_errors import THIS_COMPUTER

CHARS_PER_TOKEN = 3.5
# Prompt tokens a picture costs in Gemma-Wisp's vision tower, and its fixed time.
IMAGE_TOKENS = 280
IMAGE_SECONDS = 0.4
# A local call also waits for scheduling, the first host sync and the stream.
CALL_OVERHEAD_S = 1.0


class EngineBusy(TimeoutError):
    """The engine stayed busy with other work past this call's wait.

    Retrying a moment later can help. A subclass of TimeoutError, so handlers
    that catch TimeoutError keep working."""


class LocalTooSlow(TimeoutError):
    """This call's own work did not finish in its budget on this Mac.

    Retrying the same request will most likely fail the same way; the
    message should suggest a smaller request instead."""


BUSY_MESSAGE = "Harbor is busy finishing something else. Try again in a moment."
TOO_SLOW_MESSAGE = (f"That was more than this {THIS_COMPUTER} could finish in time. "
                    "Try a shorter or smaller request.")


@dataclass(frozen=True)
class PerfClass:
    name: str
    prefill_tps: float   # prompt tokens read per second
    decode_tps: float    # tokens written per second
    known: bool = True   # False: the chip was not recognised, the speeds are a guess

    @property
    def slow(self) -> bool:
        """A known base-chip speed or below: callers may trim optional work.

        An unrecognised chip gets cautious (slow) budgets but never loses features:
        trimming needs a chip known to be slow."""
        return self.known and self.decode_tps < 40.0


# Estimates for Gemma-Wisp (Gemma 4 E4B, about 4.5-bit) with the bundled engine.
# Decode follows memory bandwidth; prefill follows GPU size. M5 Pro is measured;
# the rest are scaled from Apple's published bandwidth and GPU core counts and
# rounded down, because an estimate that is too slow only gives more time.
_CLASSES: dict[str, PerfClass] = {
    "m1": PerfClass("m1", 280, 22),
    "m1_pro": PerfClass("m1_pro", 600, 42),
    "m1_max": PerfClass("m1_max", 1000, 58),
    "m1_ultra": PerfClass("m1_ultra", 1600, 66),
    "m2": PerfClass("m2", 380, 28),
    "m2_pro": PerfClass("m2_pro", 720, 46),
    "m2_max": PerfClass("m2_max", 1250, 62),
    "m2_ultra": PerfClass("m2_ultra", 2000, 72),
    "m3": PerfClass("m3", 440, 29),
    "m3_pro": PerfClass("m3_pro", 760, 42),
    "m3_max": PerfClass("m3_max", 1600, 70),
    "m3_ultra": PerfClass("m3_ultra", 2600, 80),
    "m4": PerfClass("m4", 620, 36),
    "m4_pro": PerfClass("m4_pro", 1300, 66),
    "m4_max": PerfClass("m4_max", 2100, 85),
    "m5": PerfClass("m5", 1400, 48),
    "m5_pro": PerfClass("m5_pro", 3000, 95),
    "m5_max": PerfClass("m5_max", 4000, 110),
}
# Unknown chip: budgets as long as the slowest supported Mac's, features kept.
_FALLBACK = PerfClass("unknown", 280, 22, known=False)

# Linux before its first measurement: an older laptop processor.
_LINUX_UNMEASURED = PerfClass("linux_unmeasured", 60, 6, known=False)

_BRAND_RE = re.compile(r"\bM(\d+)(?:\s+(Pro|Max|Ultra))?\b", re.IGNORECASE)


def classify(brand: str) -> PerfClass:
    """The class for a `machdep.cpu.brand_string` such as "Apple M2 Pro".

    A newer generation than the table knows takes the newest known class of the
    same tier; anything unparseable takes the cautious fallback."""
    m = _BRAND_RE.search(brand or "")
    if not m:
        return _FALLBACK
    gen = int(m.group(1))
    tier = (m.group(2) or "").lower()
    suffix = f"_{tier}" if tier else ""
    known = sorted({int(k[1:].split("_")[0]) for k in _CLASSES})
    if gen < known[0]:
        return _FALLBACK
    for g in sorted((g for g in known if g <= gen), reverse=True):
        found = _CLASSES.get(f"m{g}{suffix}")
        if found is not None:
            return found
    return _FALLBACK


_lock = threading.Lock()
_class: PerfClass | None = None
# Observed wall time / estimated time, smoothed. 1.0 = the class is right.
_slowdown = 1.0
_SLOWDOWN_MIN, _SLOWDOWN_MAX = 0.6, 3.0
_SMOOTHING = 0.3


def _brand() -> str:
    from service import hostplatform
    if hostplatform.IS_LINUX:
        return ""
    try:
        return subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
                              capture_output=True, text=True, timeout=3,
                              check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def perf_class() -> PerfClass:
    """This Mac's class: HARBOR_PERF_CLASS when set, else from the chip name.
    Read once per process, except on Linux (the engine's own measurement)."""
    global _class
    forced = os.environ.get("HARBOR_PERF_CLASS", "").strip().lower()
    if forced:
        return _CLASSES.get(forced, _FALLBACK)
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.engine.linux import managed
        if managed():
            # Measured on this computer, and different again after the engine changes device.
            from service.engine.linux.runtime import current
            speed = current().speed()
            return (_LINUX_UNMEASURED if speed is None
                    else PerfClass("linux", speed.read_tps, speed.write_tps))
        return _LINUX_UNMEASURED
    with _lock:
        if _class is None:
            _class = classify(_brand())
        return _class


def slowdown() -> float:
    with _lock:
        return _slowdown


def chars_to_tokens(chars: int) -> int:
    return int(max(0, chars) / CHARS_PER_TOKEN)


def estimate_seconds(prompt_tokens: int = 0, out_tokens: int = 0, *,
                     images: int = 0, prompt_chars: int = 0) -> float:
    """Expected wall time of one local call on this Mac, overhead included."""
    pc = perf_class()
    tokens = max(0, prompt_tokens) + chars_to_tokens(prompt_chars) + IMAGE_TOKENS * max(0, images)
    raw = (tokens / pc.prefill_tps + max(0, out_tokens) / pc.decode_tps
           + IMAGE_SECONDS * max(0, images) + CALL_OVERHEAD_S)
    return raw * slowdown()


def local_timeout(base_s: float, *, prompt_tokens: int = 0, prompt_chars: int = 0,
                  out_tokens: int = 0, images: int = 0, margin: float = 1.5,
                  cap_s: float | None = None) -> float:
    """A budget for one call: at least `base_s`, and at least `margin` times the
    estimate for this Mac, at most `cap_s` (never below `base_s`).

    Under cloud-everything mode the cloud rule applies instead."""
    try:
        from service.inference import remote_policy
        if remote_policy.cloud_everything_active():
            return remote_policy.cloud_call_timeout(
                base_s, out_tokens,
                input_chars=prompt_chars + int(prompt_tokens * CHARS_PER_TOKEN))
    except Exception:  # noqa: BLE001 - a policy read must never break a budget
        pass
    need = estimate_seconds(prompt_tokens, out_tokens, images=images,
                            prompt_chars=prompt_chars) * margin
    budget = max(base_s, need)
    if cap_s is not None:
        budget = min(budget, max(cap_s, base_s))
    return budget


def observe(prompt_tokens: int, out_tokens: int, elapsed_s: float, *, images: int = 0) -> None:
    """Record one finished local call so later estimates follow this Mac.

    Tiny calls (under two seconds expected) say little about throughput and are
    ignored. The factor is smoothed and bounded so one stall cannot run away."""
    global _slowdown
    if elapsed_s <= 0 or (prompt_tokens <= 0 and out_tokens <= 0):
        return
    pc = perf_class()
    tokens = max(0, prompt_tokens) + IMAGE_TOKENS * max(0, images)
    expected = (tokens / pc.prefill_tps + max(0, out_tokens) / pc.decode_tps
                + IMAGE_SECONDS * max(0, images) + CALL_OVERHEAD_S)
    if expected < 2.0:
        return
    ratio = min(_SLOWDOWN_MAX, max(_SLOWDOWN_MIN, elapsed_s / expected))
    with _lock:
        _slowdown = min(_SLOWDOWN_MAX, max(_SLOWDOWN_MIN,
                        (1 - _SMOOTHING) * _slowdown + _SMOOTHING * ratio))


def _reset_for_tests() -> None:
    global _class, _slowdown
    with _lock:
        _class = None
        _slowdown = 1.0
