#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KeepBreaker: generate Keep-compatible FIT running records (personal use).

The generated files mirror the structure of the user's own Keep/GarSync FIT
exports (see ``运动记录示例/``): 14-byte FIT header with both CRCs, file_id,
device_info, sport, timer start event, records, 1 km auto-laps, session and
activity messages.

Only the Python standard library is required.

Typical usage::

    python keep_fit_gen.py --out output --count 30 --seed 20261203
    python keep_fit_verify.py --dir output

The data model is deliberately simple but internally consistent:

* 400 m stadium track at the campus sports field (parameters fitted from the
  sample FIT files), counter-clockwise, same start point as the samples.
* Each run is 25:00-29:50 long, 3.05-3.16 km, with 4 laps (three 1 km
  auto-laps plus the tail).
* Timestamps are written in UTC; filenames use local time (UTC+8).
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import struct
import sys
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Sequence

# ---------------------------------------------------------------------------
# FIT constants
# ---------------------------------------------------------------------------

FIT_EPOCH = datetime(1989, 12, 31, tzinfo=timezone.utc)
PROFILE_VERSION = 21188
PROTOCOL_VERSION = 0x20
LOCAL_TZ = timezone(timedelta(hours=8))  # Asia/Shanghai, no DST

# Global message numbers (FIT profile).
MSG_FILE_ID = 0
MSG_SPORT = 12
MSG_SESSION = 18
MSG_LAP = 19
MSG_RECORD = 20
MSG_EVENT = 21
MSG_DEVICE_INFO = 23
MSG_ACTIVITY = 34

# Local message types: copied from the sample Keep exports.
LT_FILE_ID = 0
LT_DEVICE_INFO = 1
LT_RECORD = 2
LT_LAP = 3
LT_SESSION = 4
LT_ACTIVITY = 5
LT_FILE_CREATOR = 6
LT_EVENT = 8
LT_SPORT = 9

# FIT base types (the values used by the sample files).
BT_ENUM = 0x00
BT_SINT8 = 0x01
BT_UINT8 = 0x02
BT_STRING = 0x07
BT_UINT16 = 0x84
BT_SINT32 = 0x85
BT_UINT32 = 0x86
BT_UINT32Z = 0x8C

INVALID_U8 = 0xFF
INVALID_U16 = 0xFFFF
INVALID_U32 = 0xFFFFFFFF
INVALID_S8 = 0x7F
INVALID_S32 = 0x7FFFFFFF

DEFAULT_SEED = 20261203
DEFAULT_COUNT = 30
DEFAULT_DAYS = 90

# ---------------------------------------------------------------------------
# Running track (fitted from the three sample FIT files)
# ---------------------------------------------------------------------------

M_PER_DEG_LAT = 111132.0
TRACK_RADIUS = 40.0                       # semicircle radius, metres
TRACK_CIRCUMFERENCE = 400.0               # metres
TRACK_HALF_STRAIGHT = (TRACK_CIRCUMFERENCE - 2.0 * math.pi * TRACK_RADIUS) / 4.0
TRACK_START_U = -17.95                    # start is 17.95 m south of the centre
TRACK_START_V = TRACK_RADIUS              # on the eastern straight
TRACK_CENTER_LAT = 39.085378 + 17.95 / M_PER_DEG_LAT
M_PER_DEG_LON = 111320.0 * math.cos(math.radians(TRACK_CENTER_LAT))
TRACK_CENTER_LON = 121.808699 - TRACK_RADIUS / M_PER_DEG_LON

# Running ranges from the description: 25-30 min, slightly over 3 km.
MIN_DURATION_S = 1500
MAX_DURATION_S = 1790
MIN_DISTANCE_CM = 305_000
MAX_DISTANCE_CM = 316_000

# Generic default body weight, used only for the calorie estimate in manifest.csv.
DEFAULT_WEIGHT_KG = 60.0

# ---------------------------------------------------------------------------
# Encoding helpers
# ---------------------------------------------------------------------------


def crc16(data: bytes) -> int:
    """CRC-16/ARC (poly 0xA001, init 0), as used by the FIT file format."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def f_u8(value: int) -> bytes:
    return struct.pack("<B", max(0, min(0xFF, int(value))))


def f_s8(value: int) -> bytes:
    return struct.pack("<b", max(-0x80, min(0x7F, int(value))))


def f_u16(value: int) -> bytes:
    return struct.pack("<H", max(0, min(0xFFFF, int(value))))


def f_u32(value: int) -> bytes:
    return struct.pack("<I", max(0, min(0xFFFFFFFF, int(value))))


def f_s32(value: int) -> bytes:
    return struct.pack("<i", max(-(2**31), min(2**31 - 1, int(value))))


def f_string(value: str, size: int) -> bytes:
    encoded = value.encode("utf-8")
    if len(encoded) >= size:
        raise ValueError(f"string {value!r} does not fit in {size} bytes")
    return encoded + b"\x00" * (size - len(encoded))


def to_semicircles(degrees: float) -> int:
    """Convert WGS84 degrees to FIT semicircles (int32)."""
    return int(round(degrees * (2**31) / 180.0))


def fit_timestamp(dt_utc: datetime) -> int:
    """Seconds since the FIT epoch (1989-12-31T00:00:00Z)."""
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    return int((dt_utc.astimezone(timezone.utc) - FIT_EPOCH).total_seconds())


def local_to_utc(dt_local: datetime) -> datetime:
    return dt_local.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc)


def fmt_hms(seconds: float) -> str:
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def pace_str(seconds_per_km: float) -> str:
    return f"{int(seconds_per_km // 60)}:{seconds_per_km % 60:04.1f}"


# ---------------------------------------------------------------------------
# FIT writer
# ---------------------------------------------------------------------------


class FitWriter:
    """Tiny FIT encoder: definitions + data messages + header/file CRCs."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def definition(
        self,
        local_type: int,
        global_num: int,
        fields: Sequence[tuple[int, int, int]],
    ) -> None:
        self.buffer += bytes([0x40 | (local_type & 0x0F), 0x00, 0x00])
        self.buffer += struct.pack("<H", global_num)
        self.buffer.append(len(fields))
        for field_num, size, base_type in fields:
            self.buffer += bytes([field_num, size, base_type])

    def data(self, local_type: int, values: Iterable[bytes]) -> None:
        self.buffer.append(local_type & 0x0F)
        for raw in values:
            self.buffer += raw

    def build(self) -> bytes:
        header = struct.pack(
            "<BBHI4s",
            14,
            PROTOCOL_VERSION,
            PROFILE_VERSION,
            len(self.buffer),
            b".FIT",
        )
        header += struct.pack("<H", crc16(header))
        body = header + bytes(self.buffer)
        return body + struct.pack("<H", crc16(body))


# ---------------------------------------------------------------------------
# Track model
# ---------------------------------------------------------------------------


def track_point(s_m: float) -> tuple[float, float]:
    """Return local ``(u_north, v_east)`` metres for the given track distance."""
    h = TRACK_HALF_STRAIGHT
    r = TRACK_RADIUS
    arc = math.pi * r
    s = s_m % TRACK_CIRCUMFERENCE

    # 1. Eastern straight, heading north.
    first = h - TRACK_START_U
    if s < first:
        return TRACK_START_U + s, TRACK_START_V
    s -= first

    # 2. Northern semicircle, east -> west.
    if s < arc:
        angle = s / r
        return h + r * math.sin(angle), r * math.cos(angle)
    s -= arc

    # 3. Western straight, heading south.
    if s < 2.0 * h:
        return h - s, -r
    s -= 2.0 * h

    # 4. Southern semicircle, west -> east.
    if s < arc:
        angle = s / r
        return -h - r * math.sin(angle), -r * math.cos(angle)
    s -= arc

    # 5. Remaining part of the eastern straight, back to the start.
    return -h + s, TRACK_START_V


def local_to_latlon(u_north: float, v_east: float) -> tuple[float, float]:
    lat = TRACK_CENTER_LAT + u_north / M_PER_DEG_LAT
    lon = TRACK_CENTER_LON + v_east / M_PER_DEG_LON
    return lat, lon


def track_point_latlon(s_m: float) -> tuple[float, float]:
    u, v = track_point(s_m)
    return local_to_latlon(u, v)


# ---------------------------------------------------------------------------
# Run specification / scheduling
# ---------------------------------------------------------------------------


@dataclass
class RunSpec:
    day: date
    start_local: datetime
    duration_s: int
    distance_cm: int
    seed: int
    index: int


@dataclass
class RunData:
    """Everything needed to encode one FIT file."""

    spec: RunSpec
    start_utc: datetime
    end_utc: datetime
    timestamps: list[int]           # FIT UTC timestamps, one per record
    distances_cm: list[int]
    speeds_mm_s: list[int | None]   # first entry is None (omitted on purpose)
    cadences: list[int | None]      # first entry is None (omitted on purpose)
    altitudes: list[int]            # raw FIT altitude values
    latitudes: list[float]
    longitudes: list[float]
    laps: list[dict]
    session: dict
    activity: dict


@dataclass
class GenOptions:
    """Every knob shared by the command line and the GUI."""

    out: str = "output"
    count: int = DEFAULT_COUNT
    seed: int = DEFAULT_SEED
    days: int = DEFAULT_DAYS
    start_date: str | None = None
    end_date: str | None = None
    exclude_dates: str | None = None
    min_duration: int = MIN_DURATION_S
    max_duration: int = MAX_DURATION_S
    min_distance_m: int = MIN_DISTANCE_CM // 100
    max_distance_m: int = MAX_DISTANCE_CM // 100
    force: bool = False
    no_zip: bool = False
    dry_run: bool = False
    with_stop_event: bool = False
    with_file_creator: bool = False
    manufacturer: int = 255
    product: int = 65535


class KeepBreakerError(Exception):
    """A user-facing problem (shown in a dialog or printed by the CLI)."""


class OutputExistsError(KeepBreakerError):
    """The output directory already contains generated FIT files."""

    def __init__(self, out_dir: Path, files: Sequence[Path]) -> None:
        self.out_dir = Path(out_dir)
        self.files = list(files)
        super().__init__(
            f"{self.out_dir} already contains {len(self.files)} activity_*.fit "
            "files; use --force to overwrite"
        )


class GenerationCancelled(KeepBreakerError):
    """The caller asked to stop between two records."""

    def __init__(self, written: Sequence[Path]) -> None:
        self.written = list(written)
        super().__init__(f"generation cancelled after {len(self.written)} file(s)")


@dataclass
class GenerationResult:
    out_dir: Path
    start_day: date
    end_day: date
    runs: list[RunData]
    manifest: Path
    summary: Path
    archive: Path | None


def _random_intervals(total_s: int, count: int, rng: random.Random) -> list[int]:
    """Random record intervals (mostly 3-9 s) whose integer sum is total_s."""
    weights: list[float] = []
    for _ in range(count):
        w = rng.uniform(3.0, 9.0)
        if rng.random() < 0.08:
            w += rng.uniform(1.0, 3.0)
        weights.append(w)
    scale = total_s / sum(weights)
    scaled = [w * scale for w in weights]
    intervals = [max(1, int(math.floor(value))) for value in scaled]
    remainder = total_s - sum(intervals)
    if remainder > 0:
        order = sorted(range(count), key=lambda i: scaled[i] - intervals[i], reverse=True)
        for k in range(remainder):
            intervals[order[k % count]] += 1
    elif remainder < 0:
        order = sorted(range(count), key=lambda i: intervals[i], reverse=True)
        k = 0
        while remainder < 0:
            idx = order[k % count]
            if intervals[idx] > 1:
                intervals[idx] -= 1
                remainder += 1
            k += 1
            if k > count * 100:
                raise RuntimeError("failed to balance record intervals")
    return intervals


def build_run(spec: RunSpec) -> RunData:
    rng = random.Random(spec.seed)

    start_utc = local_to_utc(spec.start_local)
    end_utc = start_utc + timedelta(seconds=spec.duration_s)
    ts0 = fit_timestamp(start_utc)

    n = max(2, int(round(spec.duration_s / 5.8)))
    intervals = _random_intervals(spec.duration_s, n, rng)
    offsets = [0]
    for dt in intervals:
        offsets.append(offsets[-1] + dt)
    assert offsets[-1] == spec.duration_s

    target_m = spec.distance_cm / 100.0
    v_mean = target_m / spec.duration_s

    phase1 = rng.uniform(0.0, 2.0 * math.pi)
    phase2 = rng.uniform(0.0, 2.0 * math.pi)
    cumulative = [0.0]
    for i, dt in enumerate(intervals):
        t_mid = (offsets[i] + offsets[i + 1]) / 2.0
        warmup = 0.75 + 0.25 * min(1.0, t_mid / 45.0)
        variation = (
            1.0
            + 0.05 * math.sin(2.0 * math.pi * t_mid / 240.0 + phase1)
            + 0.04 * math.sin(2.0 * math.pi * t_mid / 95.0 + phase2)
        )
        speed = v_mean * warmup * variation * (1.0 + rng.gauss(0.0, 0.04))
        speed = max(0.60 * v_mean, min(1.50 * v_mean, speed))
        cumulative.append(cumulative[-1] + speed * dt)

    scale = target_m / cumulative[-1]
    distances_cm = [int(round(value * scale * 100.0)) for value in cumulative]
    distances_cm[0] = 0
    distances_cm[-1] = spec.distance_cm
    # Guard against any rounding inversion.
    for i in range(1, len(distances_cm)):
        if distances_cm[i] < distances_cm[i - 1]:
            distances_cm[i] = distances_cm[i - 1]

    timestamps = [ts0 + offset for offset in offsets]

    speeds_mm_s: list[int | None] = [None]
    cadences: list[int | None] = [None]
    for i in range(1, len(timestamps)):
        dt = offsets[i] - offsets[i - 1]
        delta_m = (distances_cm[i] - distances_cm[i - 1]) / 100.0
        speed_m_s = delta_m / dt if dt else 0.0
        speeds_mm_s.append(max(1, min(0xFFFF, int(round(speed_m_s * 1000.0)))))
        t_mid = (offsets[i - 1] + offsets[i]) / 2.0
        ramp = min(1.0, 0.15 + 0.85 * t_mid / 60.0)
        cadence = int(round((30.0 * speed_m_s + 5.0) * ramp + rng.gauss(0.0, 2.5)))
        cadences.append(max(5, min(88, cadence)))

    altitudes: list[int] = []
    for dist_cm in distances_cm:
        s_m = dist_cm / 100.0
        altitude_m = (
            5.0
            + 0.25 * math.sin(2.0 * math.pi * s_m / 850.0)
            + rng.gauss(0.0, 0.12)
        )
        altitudes.append(max(0, min(0xFFFF, int(round((altitude_m + 500.0) * 5.0)))))

    latitudes: list[float] = []
    longitudes: list[float] = []
    for i, dist_cm in enumerate(distances_cm):
        u, v = track_point(dist_cm / 100.0)
        if i == 0:
            jitter_east = 0.0
            jitter_north = 0.0
        else:
            jitter_east = rng.gauss(0.0, 1.2)
            jitter_north = rng.gauss(0.0, 1.2)
            radius = math.hypot(jitter_east, jitter_north)
            if radius > 3.5:
                jitter_east *= 3.5 / radius
                jitter_north *= 3.5 / radius
        lat, lon = local_to_latlon(u + jitter_north, v + jitter_east)
        latitudes.append(lat)
        longitudes.append(lon)

    # 1 km auto-laps: cut at the first record that reaches each threshold.
    boundaries: list[int] = []
    for threshold in (100_000, 200_000, 300_000):
        boundary = next(
            (i for i, value in enumerate(distances_cm) if value >= threshold), None
        )
        if boundary is None:
            raise RuntimeError("run distance does not reach the expected lap threshold")
        boundaries.append(boundary)

    lap_starts = [0] + boundaries
    lap_ends = boundaries + [len(timestamps) - 1]
    laps: list[dict] = []
    for lap_index, (start_i, end_i) in enumerate(zip(lap_starts, lap_ends)):
        if end_i <= start_i:
            raise RuntimeError("empty lap")
        lap_dist_cm = distances_cm[end_i] - distances_cm[start_i]
        timer_ms = (timestamps[end_i] - timestamps[start_i]) * 1000
        if timer_ms <= 0:
            raise RuntimeError("empty lap interval")
        lap_cadences = [
            cad for cad in cadences[start_i : end_i + 1] if cad is not None
        ]
        avg_cadence = (
            int(round(sum(lap_cadences) / len(lap_cadences))) if lap_cadences else 0
        )
        laps.append(
            {
                "start_time": timestamps[start_i],
                "end_time": timestamps[end_i],
                "distance_cm": lap_dist_cm,
                "timer_ms": timer_ms,
                "avg_speed_mm_s": int(round(lap_dist_cm * 10000.0 / timer_ms)),
                "avg_cadence": avg_cadence,
                "index": lap_index,
            }
        )

    total_dist_cm = distances_cm[-1]
    timer_ms = spec.duration_s * 1000
    avg_speed_mm_s = int(round(total_dist_cm * 10000.0 / timer_ms))
    valid_speeds = [s for s in speeds_mm_s if s is not None]
    max_speed_mm_s = max(valid_speeds) if valid_speeds else 0
    valid_cadences = [c for c in cadences if c is not None]
    avg_cadence = (
        int(round(sum(valid_cadences) / len(valid_cadences)))
        if valid_cadences
        else 0
    )

    altitudes_m = [raw / 5.0 - 500.0 for raw in altitudes]
    ascent = 0.0
    descent = 0.0
    for prev, cur in zip(altitudes_m, altitudes_m[1:]):
        delta = cur - prev
        if delta > 0.0:
            ascent += delta
        else:
            descent -= delta

    session = {
        "start_time": timestamps[0],
        "end_time": timestamps[-1],
        "distance_cm": total_dist_cm,
        "timer_ms": timer_ms,
        "avg_speed_mm_s": avg_speed_mm_s,
        "max_speed_mm_s": max_speed_mm_s,
        "avg_cadence": avg_cadence,
        "ascent": int(round(ascent)),
        "descent": int(round(descent)),
        "num_laps": len(laps),
    }

    activity = {
        "end_time": timestamps[-1],
        "local_end": timestamps[-1] + 8 * 3600,
        "timer_ms": timer_ms,
    }

    return RunData(
        spec=spec,
        start_utc=start_utc,
        end_utc=end_utc,
        timestamps=timestamps,
        distances_cm=distances_cm,
        speeds_mm_s=speeds_mm_s,
        cadences=cadences,
        altitudes=altitudes,
        latitudes=latitudes,
        longitudes=longitudes,
        laps=laps,
        session=session,
        activity=activity,
    )


def encode_run(run: RunData, opts: argparse.Namespace) -> bytes:
    manufacturer = int(getattr(opts, "manufacturer", 255))
    product = int(getattr(opts, "product", 65535))
    with_stop_event = bool(getattr(opts, "with_stop_event", False))
    with_file_creator = bool(getattr(opts, "with_file_creator", False))

    writer = FitWriter()

    # file_id -----------------------------------------------------------------
    writer.definition(
        LT_FILE_ID,
        MSG_FILE_ID,
        [
            (0, 1, BT_ENUM),
            (1, 2, BT_UINT16),
            (2, 2, BT_UINT16),
            (3, 4, BT_UINT32Z),
            (4, 4, BT_UINT32),
        ],
    )
    writer.data(
        LT_FILE_ID,
        [
            f_u8(4),                       # type = activity
            f_u16(manufacturer),           # manufacturer
            f_u16(product),                # product
            f_u32(0),                      # serial number
            f_u32(fit_timestamp(run.start_utc)),
        ],
    )

    if with_file_creator:
        writer.definition(
            LT_FILE_CREATOR,
            49,
            [(0, 2, BT_UINT16), (1, 1, BT_UINT8)],
        )
        writer.data(LT_FILE_CREATOR, [f_u16(PROFILE_VERSION), f_u8(1)])

    # device_info -------------------------------------------------------------
    writer.definition(
        LT_DEVICE_INFO,
        MSG_DEVICE_INFO,
        [
            (0, 1, BT_UINT8),
            (2, 2, BT_UINT16),
            (27, 5, BT_STRING),
            (253, 4, BT_UINT32),
        ],
    )
    writer.data(
        LT_DEVICE_INFO,
        [
            f_u8(0),
            f_u16(manufacturer),
            f_string("KEEP", 5),
            f_u32(fit_timestamp(run.start_utc)),
        ],
    )

    # sport -------------------------------------------------------------------
    writer.definition(
        LT_SPORT,
        MSG_SPORT,
        [(0, 1, BT_ENUM), (1, 1, BT_ENUM), (3, 4, BT_STRING)],
    )
    writer.data(LT_SPORT, [f_u8(1), f_u8(0), f_string("run", 4)])

    # timer start event -------------------------------------------------------
    writer.definition(
        LT_EVENT,
        MSG_EVENT,
        [(253, 4, BT_UINT32), (0, 1, BT_ENUM), (1, 1, BT_ENUM)],
    )
    writer.data(
        LT_EVENT,
        [f_u32(run.timestamps[0]), f_u8(0), f_u8(0)],
    )

    # first record: position only (matches Keep's export) --------------------
    writer.definition(
        LT_RECORD,
        MSG_RECORD,
        [
            (253, 4, BT_UINT32),
            (0, 4, BT_SINT32),
            (1, 4, BT_SINT32),
            (2, 2, BT_UINT16),
            (5, 4, BT_UINT32),
        ],
    )
    writer.data(
        LT_RECORD,
        [
            f_u32(run.timestamps[0]),
            f_s32(to_semicircles(run.latitudes[0])),
            f_s32(to_semicircles(run.longitudes[0])),
            f_u16(run.altitudes[0]),
            f_u32(run.distances_cm[0]),
        ],
    )

    # full record definition, used from the second record onwards ------------
    writer.definition(
        LT_RECORD,
        MSG_RECORD,
        [
            (253, 4, BT_UINT32),
            (0, 4, BT_SINT32),
            (1, 4, BT_SINT32),
            (2, 2, BT_UINT16),
            (6, 2, BT_UINT16),
            (4, 1, BT_UINT8),
            (5, 4, BT_UINT32),
        ],
    )
    for i in range(1, len(run.timestamps)):
        speed = run.speeds_mm_s[i]
        cadence = run.cadences[i]
        writer.data(
            LT_RECORD,
            [
                f_u32(run.timestamps[i]),
                f_s32(to_semicircles(run.latitudes[i])),
                f_s32(to_semicircles(run.longitudes[i])),
                f_u16(run.altitudes[i]),
                f_u16(speed if speed is not None else 0),
                f_u8(cadence if cadence is not None else 0),
                f_u32(run.distances_cm[i]),
            ],
        )

    if with_stop_event:
        writer.data(
            LT_EVENT,
            [f_u32(run.timestamps[-1]), f_u8(0), f_u8(1)],
        )

    # laps --------------------------------------------------------------------
    writer.definition(
        LT_LAP,
        MSG_LAP,
        [
            (2, 4, BT_UINT32),
            (253, 4, BT_UINT32),
            (9, 4, BT_UINT32),
            (8, 4, BT_UINT32),
            (7, 4, BT_UINT32),
            (52, 4, BT_UINT32),
            (13, 2, BT_UINT16),
            (14, 2, BT_UINT16),
            (15, 1, BT_UINT8),
            (16, 1, BT_UINT8),
            (17, 1, BT_UINT8),
            (18, 1, BT_UINT8),
            (19, 2, BT_UINT16),
            (20, 2, BT_UINT16),
            (21, 2, BT_UINT16),
            (22, 2, BT_UINT16),
            (11, 2, BT_UINT16),
            (0, 1, BT_ENUM),
            (1, 1, BT_ENUM),
        ],
    )
    for lap in run.laps:
        writer.data(
            LT_LAP,
            [
                f_u32(lap["start_time"]),
                f_u32(lap["end_time"]),
                f_u32(lap["distance_cm"]),
                f_u32(lap["timer_ms"]),
                f_u32(lap["timer_ms"]),
                f_u32(lap["timer_ms"]),
                f_u16(lap["avg_speed_mm_s"]),
                f_u16(INVALID_U16),          # max_speed
                f_u8(INVALID_U8),            # avg_heart_rate
                f_u8(INVALID_U8),            # max_heart_rate
                f_u8(lap["avg_cadence"]),    # avg_cadence
                f_u8(INVALID_U8),            # max_cadence
                f_u16(INVALID_U16),          # total_ascent
                f_u16(INVALID_U16),          # total_descent
                f_u16(INVALID_U16),          # total_training_effect
                f_u16(INVALID_U16),          # total_anaerobic_training_effect
                f_u16(INVALID_U16),          # total_calories
                f_u8(9),                     # event = lap
                f_u8(1),                     # event_type = stop
            ],
        )

    # session -----------------------------------------------------------------
    writer.definition(
        LT_SESSION,
        MSG_SESSION,
        [
            (2, 4, BT_UINT32),
            (253, 4, BT_UINT32),
            (9, 4, BT_UINT32),
            (8, 4, BT_UINT32),
            (7, 4, BT_UINT32),
            (14, 2, BT_UINT16),
            (15, 2, BT_UINT16),
            (16, 1, BT_UINT8),
            (17, 1, BT_UINT8),
            (64, 1, BT_UINT8),
            (103, 1, BT_UINT8),
            (114, 1, BT_SINT8),
            (5, 1, BT_ENUM),
            (6, 1, BT_ENUM),
            (11, 2, BT_UINT16),
            (20, 2, BT_UINT16),
            (21, 2, BT_UINT16),
            (18, 1, BT_UINT8),
            (19, 1, BT_UINT8),
            (34, 2, BT_UINT16),
            (35, 2, BT_UINT16),
            (36, 2, BT_UINT16),
            (48, 4, BT_UINT32),
            (168, 4, BT_SINT32),
            (57, 1, BT_SINT8),
            (58, 1, BT_SINT8),
            (150, 1, BT_SINT8),
            (110, 7, BT_STRING),
            (22, 2, BT_UINT16),
            (23, 2, BT_UINT16),
            (50, 2, BT_UINT16),
            (71, 2, BT_UINT16),
            (25, 2, BT_UINT16),
            (26, 2, BT_UINT16),
            (0, 1, BT_ENUM),
            (1, 1, BT_ENUM),
        ],
    )
    session = run.session
    writer.data(
        LT_SESSION,
        [
            f_u32(session["start_time"]),
            f_u32(session["end_time"]),
            f_u32(session["distance_cm"]),
            f_u32(session["timer_ms"]),
            f_u32(session["timer_ms"]),
            f_u16(session["avg_speed_mm_s"]),
            f_u16(session["max_speed_mm_s"]),
            f_u8(INVALID_U8),                # avg_heart_rate
            f_u8(INVALID_U8),                # max_heart_rate
            f_u8(INVALID_U8),                # min_heart_rate
            f_u8(INVALID_U8),                # (unused / invalid)
            f_s8(INVALID_S8),                # avg_left_pco
            f_u8(1),                         # sport = running
            f_u8(0),                         # sub_sport = generic
            f_u16(INVALID_U16),              # total_calories
            f_u16(INVALID_U16),              # avg_power
            f_u16(INVALID_U16),              # max_power
            f_u8(session["avg_cadence"]),    # avg_cadence
            f_u8(INVALID_U8),                # max_cadence
            f_u16(INVALID_U16),              # normalized_power
            f_u16(INVALID_U16),              # training_stress_score
            f_u16(INVALID_U16),              # intensity_factor
            f_u32(INVALID_U32),              # total_work
            f_s32(INVALID_S32),              # training_load_peak
            f_s8(INVALID_S8),                # avg_temperature
            f_s8(INVALID_S8),                # max_temperature
            f_s8(INVALID_S8),                # min_temperature
            f_string("normal", 7),           # sport_profile_name
            f_u16(session["ascent"]),        # total_ascent
            f_u16(session["descent"]),       # total_descent
            f_u16(INVALID_U16),              # max_altitude
            f_u16(INVALID_U16),              # min_altitude
            f_u16(0),                        # first_lap_index
            f_u16(session["num_laps"]),      # num_laps
            f_u8(0),                         # event = timer
            f_u8(4),                         # event_type = stop_all
        ],
    )

    # activity ----------------------------------------------------------------
    writer.definition(
        LT_ACTIVITY,
        MSG_ACTIVITY,
        [
            (253, 4, BT_UINT32),
            (5, 4, BT_UINT32),
            (0, 4, BT_UINT32),
            (1, 2, BT_UINT16),
            (2, 1, BT_ENUM),
            (3, 1, BT_ENUM),
            (4, 1, BT_ENUM),
        ],
    )
    writer.data(
        LT_ACTIVITY,
        [
            f_u32(run.activity["end_time"]),
            f_u32(run.activity["local_end"]),
            f_u32(run.activity["timer_ms"]),
            f_u16(1),                        # num_sessions
            f_u8(0),                         # type = manual
            f_u8(26),                        # event = activity
            f_u8(1),                         # event_type = stop
        ],
    )

    return writer.build()


# ---------------------------------------------------------------------------
# Date / time planning
# ---------------------------------------------------------------------------


def parse_iso_date(value: str) -> date:
    return date.fromisoformat(value)


def parse_exclude_dates(value: str | None) -> set[date]:
    if not value:
        return set()
    result: set[date] = set()
    for item in value.split(","):
        item = item.strip()
        if item:
            result.add(date.fromisoformat(item))
    return result


def validate_options(opts: GenOptions) -> None:
    """Range checks shared by the CLI and the GUI."""
    if opts.count <= 0:
        raise KeepBreakerError("--count must be positive")
    if opts.min_duration < 60 or opts.max_duration < opts.min_duration:
        raise KeepBreakerError("invalid duration range")
    if opts.min_distance_m < 3000 or opts.max_distance_m < opts.min_distance_m:
        raise KeepBreakerError("invalid distance range")
    if not (0 <= int(opts.manufacturer) <= 0xFFFF):
        raise KeepBreakerError("--manufacturer must be between 0 and 65535")
    if not (0 <= int(opts.product) <= 0xFFFF):
        raise KeepBreakerError("--product must be between 0 and 65535")


def plan_runs(opts: GenOptions) -> tuple[date, date, list[RunSpec]]:
    today_local = datetime.now(LOCAL_TZ).date()

    if opts.end_date:
        end_day = parse_iso_date(opts.end_date)
    else:
        end_day = today_local - timedelta(days=1)

    if opts.start_date:
        start_day = parse_iso_date(opts.start_date)
        if not opts.end_date:
            end_day = start_day + timedelta(days=opts.days - 1)
    else:
        start_day = end_day - timedelta(days=opts.days - 1)

    if start_day > end_day:
        raise KeepBreakerError("--start-date must not be after --end-date")
    if end_day >= today_local:
        raise KeepBreakerError(
            "the end date must be in the past (today is "
            f"{today_local.isoformat()}); use --end-date explicitly if needed"
        )

    total_days = (end_day - start_day).days + 1
    if opts.count > total_days:
        raise KeepBreakerError(
            f"cannot fit {opts.count} runs into a {total_days}-day window"
        )

    excluded = parse_exclude_dates(opts.exclude_dates)
    rng = random.Random(opts.seed)

    # Split the window into `count` disjoint bins and pick one day per bin.
    bins: list[tuple[date, date]] = []
    for i in range(opts.count):
        lo = start_day + timedelta(days=(total_days * i) // opts.count)
        hi = start_day + timedelta(days=(total_days * (i + 1)) // opts.count - 1)
        bins.append((lo, hi))

    used: set[date] = set()
    chosen: list[date] = []
    for lo, hi in bins:
        candidates = [
            lo + timedelta(days=d)
            for d in range((hi - lo).days + 1)
            if (lo + timedelta(days=d)) not in excluded
            and (lo + timedelta(days=d)) not in used
        ]
        if not candidates:
            # Fall back to any unused, non-excluded day in the whole window.
            candidates = [
                start_day + timedelta(days=d)
                for d in range(total_days)
                if (start_day + timedelta(days=d)) not in excluded
                and (start_day + timedelta(days=d)) not in used
            ]
        if not candidates:
            raise KeepBreakerError("not enough non-excluded dates in the window")
        picked = rng.choice(candidates)
        used.add(picked)
        chosen.append(picked)

    chosen.sort()
    runs: list[RunSpec] = []
    for index, day in enumerate(chosen):
        minutes = rng.randint(16 * 60 + 50, 18 * 60 + 55)
        hour, minute = divmod(minutes, 60)
        second = rng.randint(0, 59)
        start_local = datetime(day.year, day.month, day.day, hour, minute, second)
        duration_s = rng.randint(opts.min_duration, opts.max_duration)
        distance_cm = rng.randint(opts.min_distance_m * 100, opts.max_distance_m * 100)
        run_seed = (opts.seed * 1_000_003) ^ (day.toordinal() * 7919) ^ (index * 104_729)
        runs.append(
            RunSpec(
                day=day,
                start_local=start_local,
                duration_s=duration_s,
                distance_cm=distance_cm,
                seed=run_seed,
                index=index,
            )
        )
    return start_day, end_day, runs


# ---------------------------------------------------------------------------
# Manifest / summary / zip
# ---------------------------------------------------------------------------


def write_manifest(out_dir: Path, runs: list[RunData]) -> Path:
    path = out_dir / "manifest.csv"
    header = [
        "file",
        "date",
        "weekday",
        "start_local",
        "end_local",
        "duration_s",
        "distance_m",
        "pace_min_per_km",
        "avg_speed_kmh",
        "laps",
        "records",
        "calories_est",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        for run in runs:
            local_start = run.spec.start_local
            local_end = local_start + timedelta(seconds=run.spec.duration_s)
            distance_m = run.spec.distance_cm / 100.0
            pace_seconds = run.spec.duration_s / (distance_m / 1000.0)
            writer.writerow(
                {
                    "file": fit_filename(run),
                    "date": run.spec.day.isoformat(),
                    "weekday": "一二三四五六日"[run.spec.day.weekday()],
                    "start_local": local_start.strftime("%Y-%m-%d %H:%M:%S"),
                    "end_local": local_end.strftime("%Y-%m-%d %H:%M:%S"),
                    "duration_s": run.spec.duration_s,
                    "distance_m": f"{distance_m:.2f}",
                    "pace_min_per_km": pace_str(pace_seconds),
                    "avg_speed_kmh": f"{distance_m / run.spec.duration_s * 3.6:.2f}",
                    "laps": len(run.laps),
                    "records": len(run.timestamps),
                    "calories_est": int(
                        round(DEFAULT_WEIGHT_KG * 1.036 * distance_m / 1000.0)
                    ),
                }
            )
    return path


def fit_filename(run: RunData) -> str:
    return f"activity_{run.spec.start_local:%Y%m%d_%H%M%S}.fit"


def write_summary(
    out_dir: Path,
    start_day: date,
    end_day: date,
    runs: list[RunData],
) -> Path:
    path = out_dir / "summary.txt"
    total_distance = sum(run.spec.distance_cm for run in runs) / 100.0
    total_duration = sum(run.spec.duration_s for run in runs)
    durations = [run.spec.duration_s for run in runs]
    distances = [run.spec.distance_cm / 100.0 for run in runs]
    paces = [d / (dist / 1000.0) for d, dist in zip(durations, distances)]
    lines = [
        "KeepBreaker 生成摘要",
        "====================",
        f"生成日期窗口: {start_day.isoformat()} ~ {end_day.isoformat()}",
        f"记录数量: {len(runs)}",
        f"总里程: {total_distance / 1000.0:.3f} km",
        f"总时长: {fmt_hms(total_duration)}",
        f"单次时长: {fmt_hms(min(durations))} ~ {fmt_hms(max(durations))}",
        f"单次里程: {min(distances) / 1000.0:.2f} ~ {max(distances) / 1000.0:.2f} km",
        f"配速范围: {pace_str(min(paces))} ~ {pace_str(max(paces))} /km",
        "",
        "逐条记录:",
    ]
    for run in runs:
        local_start = run.spec.start_local
        distance_m = run.spec.distance_cm / 100.0
        pace_seconds = run.spec.duration_s / (distance_m / 1000.0)
        lines.append(
            f"  {local_start:%Y-%m-%d %H:%M:%S}  "
            f"{fmt_hms(run.spec.duration_s):>7}  "
            f"{distance_m / 1000.0:5.2f} km  "
            f"{pace_str(pace_seconds)}/km  "
            f"{len(run.laps)} laps  "
            f"{len(run.timestamps)} records  "
            f"{fit_filename(run)}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return path


def write_zip(out_dir: Path, runs: list[RunData], extra_files: Sequence[Path]) -> Path:
    path = out_dir / f"keep_fit_{len(runs)}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for run in runs:
            file_path = out_dir / fit_filename(run)
            archive.write(file_path, arcname=file_path.name)
        for extra in extra_files:
            archive.write(extra, arcname=extra.name)
    return path


ARTIFACT_PATTERNS = (
    "activity_*.fit",
    "manifest.csv",
    "summary.txt",
    "keep_fit_*.zip",
    "track_preview.png",
)


def generated_artifacts(out_dir: Path) -> list[Path]:
    """Every file this tool may have written into ``out_dir``."""
    out_dir = Path(out_dir)
    found: list[Path] = []
    for pattern in ARTIFACT_PATTERNS:
        found.extend(out_dir.glob(pattern))
    return sorted({path for path in found if path.is_file()})


def clean_generated_artifacts(out_dir: Path) -> list[Path]:
    """Delete only files produced by KeepBreaker; return what was removed."""
    removed: list[Path] = []
    for path in generated_artifacts(out_dir):
        path.unlink()
        removed.append(path)
    return removed


def generate(
    opts: GenOptions,
    progress: Callable[[int, int, RunData], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> GenerationResult:
    """Generate one batch; shared by the CLI and the GUI."""
    validate_options(opts)
    out_dir = Path(opts.out)
    start_day, end_day, specs = plan_runs(opts)

    existing = sorted(out_dir.glob("activity_*.fit"))
    if existing and not opts.force:
        raise OutputExistsError(out_dir, existing)

    out_dir.mkdir(parents=True, exist_ok=True)
    run_data: list[RunData] = []
    written: list[Path] = []
    for index, spec in enumerate(specs, start=1):
        if should_cancel is not None and should_cancel():
            raise GenerationCancelled(written)
        data = build_run(spec)
        payload = encode_run(data, opts)
        target = out_dir / fit_filename(data)
        # Write-then-rename so a cancel never leaves a half-written FIT file.
        temp = target.with_name(target.name + ".tmp")
        temp.write_bytes(payload)
        temp.replace(target)
        written.append(target)
        run_data.append(data)
        if progress is not None:
            progress(index, len(specs), data)

    manifest = write_manifest(out_dir, run_data)
    summary = write_summary(out_dir, start_day, end_day, run_data)
    extras: list[Path] = [manifest, summary]
    archive: Path | None = None
    if not opts.no_zip:
        archive = write_zip(out_dir, run_data, extras)
    return GenerationResult(
        out_dir=out_dir,
        start_day=start_day,
        end_day=end_day,
        runs=run_data,
        manifest=manifest,
        summary=summary,
        archive=archive,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Batch-generate Keep-compatible FIT running records (personal use)."
    )
    parser.add_argument("--out", default="output", help="output directory")
    parser.add_argument(
        "--count", type=int, default=DEFAULT_COUNT, help="number of FIT files"
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="random seed")
    parser.add_argument(
        "--days", type=int, default=DEFAULT_DAYS, help="window size in days"
    )
    parser.add_argument("--start-date", help="window start, YYYY-MM-DD")
    parser.add_argument("--end-date", help="window end (must be in the past), YYYY-MM-DD")
    parser.add_argument(
        "--exclude-dates",
        help="comma-separated dates (YYYY-MM-DD) to avoid",
    )
    parser.add_argument(
        "--min-duration", type=int, default=MIN_DURATION_S, help="seconds"
    )
    parser.add_argument(
        "--max-duration", type=int, default=MAX_DURATION_S, help="seconds"
    )
    parser.add_argument(
        "--min-distance-m", type=int, default=MIN_DISTANCE_CM // 100, help="metres"
    )
    parser.add_argument(
        "--max-distance-m", type=int, default=MAX_DISTANCE_CM // 100, help="metres"
    )
    parser.add_argument("--force", action="store_true", help="overwrite existing files")
    parser.add_argument("--no-zip", action="store_true", help="do not create the zip")
    parser.add_argument("--dry-run", action="store_true", help="only print the plan")
    parser.add_argument(
        "--with-stop-event",
        action="store_true",
        help="add a timer stop event (fallback for strict importers)",
    )
    parser.add_argument(
        "--with-file-creator",
        action="store_true",
        help="add a file_creator message (fallback for strict importers)",
    )
    parser.add_argument(
        "--manufacturer",
        type=int,
        default=255,
        help="FIT manufacturer id (default matches the samples)",
    )
    parser.add_argument(
        "--product",
        type=int,
        default=65535,
        help="FIT product id (default matches the samples)",
    )
    return parser


def options_from_namespace(ns: argparse.Namespace) -> GenOptions:
    """Convert parsed CLI arguments into the shared options object."""
    return GenOptions(
        out=ns.out,
        count=ns.count,
        seed=ns.seed,
        days=ns.days,
        start_date=ns.start_date,
        end_date=ns.end_date,
        exclude_dates=ns.exclude_dates,
        min_duration=ns.min_duration,
        max_duration=ns.max_duration,
        min_distance_m=ns.min_distance_m,
        max_distance_m=ns.max_distance_m,
        force=ns.force,
        no_zip=ns.no_zip,
        dry_run=ns.dry_run,
        with_stop_event=ns.with_stop_event,
        with_file_creator=ns.with_file_creator,
        manufacturer=ns.manufacturer,
        product=ns.product,
    )


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.count <= 0:
        parser.error("--count must be positive")
    if args.min_duration < 60 or args.max_duration < args.min_duration:
        parser.error("invalid duration range")
    if args.min_distance_m < 3000 or args.max_distance_m < args.min_distance_m:
        parser.error("invalid distance range")

    opts = options_from_namespace(args)
    out_dir = Path(opts.out)
    try:
        start_day, end_day, specs = plan_runs(opts)
    except KeepBreakerError as exc:
        print(exc, file=sys.stderr)
        return 1

    existing = sorted(out_dir.glob("activity_*.fit"))
    if existing and not opts.force and not opts.dry_run:
        print(OutputExistsError(out_dir, existing), file=sys.stderr)
        return 1

    print(f"window: {start_day} ~ {end_day} ({len(specs)} runs)")
    if opts.dry_run:
        for spec in specs:
            print(
                f"  {spec.start_local:%Y-%m-%d %H:%M:%S}  "
                f"{fmt_hms(spec.duration_s)}  "
                f"{spec.distance_cm / 100.0 / 1000.0:.2f} km  "
                f"{spec.day:%Y-%m-%d}"
            )
        return 0

    def on_progress(index: int, total: int, data: RunData) -> None:
        target = out_dir / fit_filename(data)
        print(
            f"wrote {target.name}  "
            f"{fmt_hms(data.spec.duration_s)}  "
            f"{data.spec.distance_cm / 100000.0:.2f} km  "
            f"{len(data.timestamps)} records  {target.stat().st_size} bytes"
        )

    try:
        result = generate(opts, progress=on_progress)
    except KeepBreakerError as exc:
        print(exc, file=sys.stderr)
        return 1

    if result.archive is not None:
        print(f"wrote {result.archive.name}")
    total_km = sum(run.spec.distance_cm for run in result.runs) / 100000.0
    total_time = sum(run.spec.duration_s for run in result.runs)
    print(
        f"done: {len(result.runs)} files, {total_km:.2f} km, "
        f"{fmt_hms(total_time)} total"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
