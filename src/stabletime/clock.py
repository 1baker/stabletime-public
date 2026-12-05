"""Conservative UTC evidence; no network, system clock or service effects."""

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from uuid import UUID, uuid4

RATE_PPM = 5_000
MAX_AGE_NS = 300_000_000_000
LIVE_AGE_NS = 30_000_000_000
OPERATORS = frozenset({"cloudflare", "netnod"})
MIN_UTC_NS = 1_767_225_600_000_000_000  # Supported Source epoch: 2026-01-01.
MAX_UTC_NS = 2_085_978_496_000_000_000  # NTP era0 rollover; never guess an era.


class Unavailable(Exception):
    """A fixed, nonsecret failure code."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class CounterStamp:
    counter: int
    frequency: int
    boot_id: str
    interrupt_earliest_ns: int | None = None
    interrupt_latest_ns: int | None = None

    def __post_init__(self):
        if (type(self.counter) is not int or not 0 <= self.counter < 2**63
                or type(self.frequency) is not int or not 0 < self.frequency < 2**63):
            raise Unavailable("COUNTER_INVALID")
        try:
            boot = UUID(self.boot_id)
            if boot.int == 0:
                raise ValueError
            object.__setattr__(self, "boot_id", str(boot))
        except (ValueError, TypeError, AttributeError):
            raise Unavailable("COUNTER_DOMAIN_INVALID") from None
        if self.interrupt_earliest_ns is not None or self.interrupt_latest_ns is not None:
            if (type(self.interrupt_earliest_ns) is not int or type(self.interrupt_latest_ns) is not int
                    or not 0 <= self.interrupt_earliest_ns <= self.interrupt_latest_ns < 100*2**64
                    or self.interrupt_latest_ns-self.interrupt_earliest_ns > 50_000_000):
                raise Unavailable("COUNTER_INTERRUPT_WITNESS_INVALID")


@dataclass(frozen=True)
class NtsObservation:
    operator: str
    stamp: CounterStamp
    earliest_ns: int
    latest_ns: int


class ClockState:
    def __init__(self):
        self._observations: tuple[NtsObservation, ...] = ()
        self._epoch = str(uuid4())
        self._generation = 0
        self._lock = RLock()
        self._last: CounterStamp | None = None

    def update(self, observations: tuple[NtsObservation, ...]) -> None:
        with self._lock:
            if (len(observations) != 2 or {s.operator for s in observations} != OPERATORS
                    or any(type(s.earliest_ns) is not int or type(s.latest_ns) is not int
                           or not MIN_UTC_NS <= s.earliest_ns <= s.latest_ns < MAX_UTC_NS
                           for s in observations)):
                self.invalidate()
                raise Unavailable("NO_INDEPENDENT_QUORUM")
            # Reject contradiction at a fixed common acquisition reference.
            # Reader-time rate uncertainty must never heal an already false pair.
            common = max((sample.stamp for sample in observations), key=lambda item: item.counter)
            try:
                projected = []
                for sample in observations:
                    lower, upper = elapsed_bounds(sample.stamp, common)
                    if upper > MAX_AGE_NS:
                        raise Unavailable("EVIDENCE_EXPIRED")
                    projected.append((sample.earliest_ns+lower, sample.latest_ns+upper))
                if max(value[0] for value in projected) > min(value[1] for value in projected):
                    raise Unavailable("SOURCE_INTERVAL_CONTRADICTION")
            except Unavailable:
                self.invalidate()
                raise
            if observations != self._observations:
                self._generation += 1
                self._observations = tuple(observations)

    def invalidate(self) -> None:
        with self._lock:
            self._observations = ()
            self._last = None
            self._epoch = str(uuid4())
            self._generation = 0

    def response(self, stamp: CounterStamp) -> dict:
        with self._lock:
            return self._response(stamp)

    def snapshot(self, counter) -> dict:
        # Serialize capture with publication: concurrent HTTP readers cannot make
        # an older pre-lock measurement look like a platform counter regression.
        with self._lock:
            try:
                return self._response(counter.read())
            except Exception:
                self.invalidate()
                raise

    def _response(self, stamp: CounterStamp) -> dict:
        if len(self._observations) != 2:
            raise Unavailable("NO_QUORUM")
        projected = []
        ages = []
        try:
            if self._last is not None:
                elapsed_bounds(self._last, stamp)
            for sample in self._observations:
                lower, upper = elapsed_bounds(sample.stamp, stamp)
                if upper > MAX_AGE_NS:
                    raise Unavailable("EVIDENCE_EXPIRED")
                projected.append((sample.earliest_ns + lower, sample.latest_ns + upper))
                ages.append(upper)
            if max(p[0] for p in projected) > min(p[1] for p in projected):
                raise Unavailable("SOURCE_INTERVAL_CONTRADICTION")
        except Unavailable:
            self.invalidate()
            raise
        self._last = stamp
        earliest = min(p[0] for p in projected)
        latest = max(p[1] for p in projected)
        if not MIN_UTC_NS <= earliest <= latest < MAX_UTC_NS:
            self.invalidate()
            raise Unavailable("UTC_RANGE_UNAVAILABLE")
        middle = (earliest + latest) // 2
        return {
            "contract_version": "2.0",
            "status": "qualified_live" if max(ages) <= LIVE_AGE_NS else "qualified_holdover",
            "bound": "finite",
            "authentication": "NTS-verified", "time_scale": "UTC-step; announced-leaps-unavailable",
            "epoch": self._epoch, "evidence_generation": self._generation,
            "operators": sorted(s.operator for s in self._observations),
            "counter_policy": {"rate_ppm": str(RATE_PPM), "maximum_age_ns": str(MAX_AGE_NS)},
            "acquisition_age_ns": str(max(ages)),
            "measurement": {"counter": str(stamp.counter), "frequency_hz": str(stamp.frequency)},
            "counter_domain": {"api": "Windows.QueryPerformanceCounter", "boot_id": stamp.boot_id},
            "estimate": {
                "earliest_utc": utc_stamp(earliest), "utc": utc_stamp(middle),
                "latest_utc": utc_stamp(latest), "maximum_error_ns": str(max(middle-earliest, latest-middle)),
            },
        }


def elapsed_bounds(before: CounterStamp, after: CounterStamp) -> tuple[int, int]:
    if (before.boot_id != after.boot_id or before.frequency != after.frequency
            or after.counter < before.counter):
        raise Unavailable("COUNTER_DOMAIN_CHANGED_OR_REGRESSED")
    numerator = (after.counter - before.counter) * 10**15
    lower = numerator // (before.frequency * (1_000_000 + RATE_PPM))
    denominator = before.frequency * (1_000_000 - RATE_PPM)
    upper = (numerator + denominator - 1) // denominator
    # Production QPC measurements carry a genuinely captured interrupt-time
    # bracket. This comparison uses THIS observation's capture, not process age,
    # so a long-running reader cannot accumulate slack that hides a later sleep.
    if before.interrupt_earliest_ns is not None or after.interrupt_earliest_ns is not None:
        if before.interrupt_earliest_ns is None or after.interrupt_earliest_ns is None:
            raise Unavailable("COUNTER_INTERRUPT_WITNESS_MISSING")
        interrupt_lower = after.interrupt_earliest_ns-before.interrupt_latest_ns-100
        interrupt_upper = after.interrupt_latest_ns-before.interrupt_earliest_ns+100
        quantum = (1_000_000_000+before.frequency-1)//before.frequency
        if upper+quantum < interrupt_lower or lower-quantum > interrupt_upper:
            raise Unavailable("COUNTER_SLEEP_OR_RATE_MISMATCH")
    return lower, upper


def utc_stamp(ns: int) -> str:
    seconds, fraction = divmod(ns, 1_000_000_000)
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{fraction:09d}Z"
