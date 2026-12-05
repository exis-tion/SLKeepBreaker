#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independent FIT parser / validator for KeepBreaker output.

This module deliberately shares no encoding code with ``keep_fit_gen.py``:
it parses the binary FIT files, checks both CRCs and validates the activity
semantics (timestamps, laps, session, activity, records, filename/date).

Usage::

    python keep_fit_verify.py --samples samples --self-test
    python keep_fit_verify.py --dir output
    python keep_fit_verify.py --dir output --preview output/track_preview.png

Only the Python standard library is required; the optional preview uses
Pillow when it is installed.
"""

from __future__ import annotations

import argparse
import csv
import math
import struct
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

FIT_EPOCH = datetime(1989, 12, 31, tzinfo=timezone.utc)
LOCAL_TZ = timezone(timedelta(hours=8))

# Track model copied from the generator (used only for range checks/preview).
TRACK_RADIUS = 40.0
TRACK_HALF_STRAIGHT = (400.0 - 2.0 * math.pi * TRACK_RADIUS) / 4.0
TRACK_START_U = -17.95
M_PER_DEG_LAT = 111132.0
TRACK_CENTER_LAT = 39.085378 + 17.95 / M_PER_DEG_LAT
M_PER_DEG_LON = 111320.0 * math.cos(math.radians(TRACK_CENTER_LAT))
TRACK_CENTER_LON = 121.808699 - TRACK_RADIUS / M_PER_DEG_LON

BASE_TYPES: dict[int, tuple[str, int]] = {
    0x00: ("enum", 1),
    0x01: ("sint8", 1),
    0x02: ("uint8", 1),
    0x83: ("sint16", 2),
    0x84: ("uint16", 2),
    0x85: ("sint32", 4),
    0x86: ("uint32", 4),
    0x07: ("string", 1),
    0x88: ("float32", 4),
    0x89: ("float64", 8),
    0x0A: ("uint8z", 1),
    0x8B: ("uint16z", 2),
    0x8C: ("uint32z", 4),
    0x0D: ("byte", 1),
    0x8E: ("sint64", 8),
    0x8F: ("uint64", 8),
    0x90: ("uint64z", 8),
}

MSG_FILE_ID = 0
MSG_SPORT = 12
MSG_SESSION = 18
MSG_LAP = 19
MSG_RECORD = 20
MSG_EVENT = 21
MSG_DEVICE_INFO = 23
MSG_ACTIVITY = 34


def crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def fit_to_datetime(value: int) -> datetime:
    return FIT_EPOCH + timedelta(seconds=value)


def local_date(value: int) -> date:
    return (fit_to_datetime(value) + timedelta(hours=8)).date()


@dataclass
class Definition:
    local_type: int
    global_num: int
    arch: int
    fields: tuple[tuple[int, int, int], ...]
    developer_fields: tuple[tuple[int, int, int], ...] = ()


@dataclass
class FitMessage:
    global_num: int
    local_type: int
    values: dict[int, Any]
    compressed: bool = False


@dataclass
class FitFile:
    path: Path
    header_size: int
    protocol: int
    profile: int
    data_size: int
    header_crc: int
    computed_header_crc: int
    file_crc: int
    computed_file_crc: int
    definitions: list[Definition]
    messages: list[FitMessage]
    raw_size: int

    def by_global(self, global_num: int) -> list[FitMessage]:
        return [message for message in self.messages if message.global_num == global_num]

    def first(self, global_num: int) -> FitMessage | None:
        found = self.by_global(global_num)
        return found[0] if found else None

    @property
    def fingerprint(self) -> tuple[tuple[int, int, tuple[tuple[int, int, int], ...]], ...]:
        """Canonical definition per (local type, global number).

        The Keep exports contain reduced record definitions mixed with the
        full one (some records have no speed/cadence).  For compatibility we
        compare the widest definition of every message type, which is the
        schema the importer ultimately uses.
        """
        canonical: dict[tuple[int, int], tuple[tuple[int, int, int], ...]] = {}
        for definition in self.definitions:
            key = (definition.local_type, definition.global_num)
            if key not in canonical or len(definition.fields) > len(canonical[key]):
                canonical[key] = definition.fields
        return tuple(
            sorted((local_type, global_num, fields) for (local_type, global_num), fields in canonical.items())
        )


def _decode_value(raw: bytes, base_type: int, byteorder: str) -> Any:
    info = BASE_TYPES.get(base_type)
    if info is None:
        raise ValueError(f"unknown FIT base type 0x{base_type:02x}")
    name, _size = info
    prefix = "<" if byteorder == "little" else ">"
    if name == "string":
        return raw.rstrip(b"\x00").decode("utf-8", errors="replace")
    if name == "float32":
        return struct.unpack(prefix + "f", raw)[0]
    if name == "float64":
        return struct.unpack(prefix + "d", raw)[0]
    if name == "byte":
        return raw.hex()
    signed = name.startswith("sint")
    return int.from_bytes(raw, byteorder=byteorder, signed=signed)


def parse_fit(path: Path) -> FitFile:
    data = path.read_bytes()
    raw_size = len(data)
    if raw_size < 16:
        raise ValueError("file is too short to be a FIT file")
    header_size = data[0]
    if header_size not in (12, 14):
        raise ValueError(f"unsupported FIT header size {header_size}")
    protocol = data[1]
    profile = struct.unpack("<H", data[2:4])[0]
    data_size = struct.unpack("<I", data[4:8])[0]
    if data[8:12] != b".FIT":
        raise ValueError(f"missing .FIT signature: {data[8:12]!r}")
    expected_size = header_size + data_size + 2
    if raw_size != expected_size:
        raise ValueError(
            f"file size {raw_size} does not match header size {header_size} + "
            f"data {data_size} + 2"
        )

    if header_size == 14:
        header_crc = struct.unpack("<H", data[12:14])[0]
        computed_header_crc = crc16(data[:12])
    else:
        header_crc = -1
        computed_header_crc = -1
    file_crc = struct.unpack("<H", data[-2:])[0]
    computed_file_crc = crc16(data[:-2])

    definitions: list[Definition] = []
    messages: list[FitMessage] = []
    defs_by_local: dict[int, Definition] = {}
    pos = header_size
    end = header_size + data_size
    last_timestamp: int | None = None

    while pos < end:
        record_header = data[pos]
        pos += 1
        compressed = bool(record_header & 0x80)
        developer_data = False

        if compressed:
            local_type = (record_header >> 5) & 0x03
            time_offset = record_header & 0x1F
            definition = defs_by_local.get(local_type)
            if definition is None:
                raise ValueError(f"compressed record references undefined lt {local_type}")
        elif record_header & 0x40:
            # Definition message.
            local_type = record_header & 0x0F
            developer_data = bool(record_header & 0x20)
            if pos >= end:
                raise ValueError("truncated definition message")
            pos += 1  # reserved
            arch = data[pos]
            if arch not in (0, 1):
                raise ValueError(f"invalid FIT architecture {arch}")
            pos += 1
            byteorder = "little" if arch == 0 else "big"
            prefix = "<" if arch == 0 else ">"
            global_num = struct.unpack(prefix + "H", data[pos : pos + 2])[0]
            pos += 2
            num_fields = data[pos]
            pos += 1
            fields: list[tuple[int, int, int]] = []
            for _ in range(num_fields):
                field_num, size, base_type = data[pos], data[pos + 1], data[pos + 2]
                pos += 3
                fields.append((field_num, size, base_type))
            developer_fields: list[tuple[int, int, int]] = []
            if developer_data:
                num_dev = data[pos]
                pos += 1
                for _ in range(num_dev):
                    field_num, size, dev_index = data[pos], data[pos + 1], data[pos + 2]
                    pos += 3
                    developer_fields.append((field_num, size, dev_index))
            definition = Definition(
                local_type=local_type,
                global_num=global_num,
                arch=arch,
                fields=tuple(fields),
                developer_fields=tuple(developer_fields),
            )
            defs_by_local[local_type] = definition
            definitions.append(definition)
            continue
        else:
            local_type = record_header & 0x0F
            developer_data = bool(record_header & 0x20)
            definition = defs_by_local.get(local_type)
            if definition is None:
                raise ValueError(f"record references undefined lt {local_type}")

        byteorder = "little" if definition.arch == 0 else "big"
        values: dict[int, Any] = {}
        for field_num, size, base_type in definition.fields:
            raw = data[pos : pos + size]
            if len(raw) != size:
                raise ValueError("truncated data field")
            pos += size
            values[field_num] = _decode_value(raw, base_type, byteorder)
        if developer_data:
            for _field_num, size, _dev_index in definition.developer_fields:
                pos += size

        if compressed:
            if 253 not in values:
                raise ValueError("compressed timestamp record has no timestamp field")
            if last_timestamp is None:
                raise ValueError("compressed timestamp without a previous timestamp")
            values[253] = last_timestamp + time_offset
        if 253 in values and isinstance(values[253], int):
            last_timestamp = values[253]

        messages.append(
            FitMessage(
                global_num=definition.global_num,
                local_type=definition.local_type,
                values=values,
                compressed=compressed,
            )
        )

    if pos != end:
        raise ValueError("parser did not end exactly at the data section boundary")

    return FitFile(
        path=path,
        header_size=header_size,
        protocol=protocol,
        profile=profile,
        data_size=data_size,
        header_crc=header_crc,
        computed_header_crc=computed_header_crc,
        file_crc=file_crc,
        computed_file_crc=computed_file_crc,
        definitions=definitions,
        messages=messages,
        raw_size=raw_size,
    )


# ---------------------------------------------------------------------------
# Single-file validation
# ---------------------------------------------------------------------------


def _require(
    condition: bool,
    errors: list[str],
    message: str,
) -> None:
    if not condition:
        errors.append(message)


def _check_crc(info: FitFile, errors: list[str]) -> None:
    _require(
        info.header_crc == info.computed_header_crc,
        errors,
        f"header CRC mismatch: stored 0x{info.header_crc:04x}, "
        f"computed 0x{info.computed_header_crc:04x}",
    )
    _require(
        info.file_crc == info.computed_file_crc,
        errors,
        f"file CRC mismatch: stored 0x{info.file_crc:04x}, "
        f"computed 0x{info.computed_file_crc:04x}",
    )
    _require(info.protocol == 0x20, errors, f"unexpected protocol {info.protocol:#x}")
    _require(
        info.profile == 21188,
        errors,
        f"unexpected profile version {info.profile}",
    )


def _as_int(value: Any) -> int | None:
    return value if isinstance(value, int) else None


def validate_file(
    info: FitFile,
    *,
    sample_fingerprint: tuple | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    check_filename: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    errors: list[str] = []
    summary: dict[str, Any] = {"file": info.path.name}

    _check_crc(info, errors)

    file_id = info.first(MSG_FILE_ID)
    sport = info.first(MSG_SPORT)
    session = info.first(MSG_SESSION)
    activity = info.first(MSG_ACTIVITY)
    device_info = info.first(MSG_DEVICE_INFO)
    events = info.by_global(MSG_EVENT)
    records = info.by_global(MSG_RECORD)
    laps = info.by_global(MSG_LAP)

    _require(file_id is not None, errors, "missing file_id message")
    _require(device_info is not None, errors, "missing device_info message")
    _require(sport is not None, errors, "missing sport message")
    _require(session is not None, errors, "missing session message")
    _require(activity is not None, errors, "missing activity message")
    _require(events, errors, "missing event message")
    _require(len(records) >= 2, errors, f"only {len(records)} record messages")
    _require(len(laps) == 4, errors, f"expected 4 laps, found {len(laps)}")

    if sample_fingerprint is not None:
        _require(
            info.fingerprint == sample_fingerprint,
            errors,
            "definition fingerprint differs from the reference fixtures",
        )

    if file_id is not None:
        values = file_id.values
        _require(values.get(0) == 4, errors, "file_id.type is not activity (4)")
        _require(
            values.get(3) == 0,
            errors,
            "file_id.serial_number is expected to be 0",
        )
        start_ts = _as_int(values.get(4))
        _require(start_ts is not None, errors, "file_id.time_created missing")
    else:
        start_ts = None

    if sport is not None:
        _require(sport.values.get(0) == 1, errors, "sport is not running")
        _require(sport.values.get(1) == 0, errors, "sub_sport is not generic")
        _require(sport.values.get(3) == "run", errors, "sport.name is not 'run'")

    if device_info is not None:
        _require(
            device_info.values.get(27) == "KEEP",
            errors,
            "device_info.product_name is not 'KEEP'",
        )

    if not records:
        return errors, summary

    record_ts = [message.values.get(253) for message in records]
    record_dist = [message.values.get(5) for message in records]
    if any(value is None for value in record_ts + record_dist):
        errors.append("record is missing timestamp or distance")
        return errors, summary

    record_ts = [int(value) for value in record_ts]
    record_dist = [int(value) for value in record_dist]

    _require(
        start_ts == record_ts[0],
        errors,
        "file_id.time_created does not match the first record",
    )

    _require(
        6 not in records[0].values and 4 not in records[0].values,
        errors,
        "the first record must omit speed/cadence (Keep export quirk)",
    )
    for index, message in enumerate(records[1:], start=1):
        values = message.values
        if 6 not in values or 4 not in values:
            errors.append(f"record {index} is missing speed/cadence")
            break
        if not (0 <= int(values[6]) <= 0xFFFF):
            errors.append(f"record {index} speed out of range")
            break
        if not (0 <= int(values[4]) <= 0xFF):
            errors.append(f"record {index} cadence out of range")
            break

    if any(b <= a for a, b in zip(record_ts, record_ts[1:])):
        errors.append("record timestamps are not strictly increasing")
    if any(b < a for a, b in zip(record_dist, record_dist[1:])):
        errors.append("record distances are not monotonic")

    duration_s = (record_ts[-1] - record_ts[0])
    distance_cm = record_dist[-1]
    _require(
        1500 <= duration_s <= 1800,
        errors,
        f"duration {duration_s}s is outside 25-30 min",
    )
    _require(
        300_000 <= distance_cm <= 320_000,
        errors,
        f"distance {distance_cm / 100.0:.2f}m is outside 3.00-3.20km",
    )

    for index in range(1, len(records)):
        dt = record_ts[index] - record_ts[index - 1]
        if dt <= 0:
            errors.append(f"record {index} has non-positive dt")
            break
        delta_m = (record_dist[index] - record_dist[index - 1]) / 100.0
        encoded = records[index].values.get(6)
        if encoded is None:
            continue
        derived = delta_m / dt
        if abs(derived - encoded / 1000.0) > 0.03:
            errors.append(
                f"record {index} speed {encoded / 1000.0:.3f} m/s is inconsistent "
                f"with distance/dt {derived:.3f} m/s"
            )
            break

    # GPS range: allow 5 m around the fitted 400 m stadium.
    lat_min = TRACK_CENTER_LAT - (TRACK_HALF_STRAIGHT + TRACK_RADIUS + 5.0) / M_PER_DEG_LAT
    lat_max = TRACK_CENTER_LAT + (TRACK_HALF_STRAIGHT + TRACK_RADIUS + 5.0) / M_PER_DEG_LAT
    lon_min = TRACK_CENTER_LON - (TRACK_RADIUS + 5.0) / M_PER_DEG_LON
    lon_max = TRACK_CENTER_LON + (TRACK_RADIUS + 5.0) / M_PER_DEG_LON
    for index, message in enumerate(records):
        lat = message.values.get(0)
        lon = message.values.get(1)
        if lat is None or lon is None:
            errors.append(f"record {index} is missing GPS position")
            break
        lat_deg = lat / (2**31) * 180.0
        lon_deg = lon / (2**31) * 180.0
        if not (lat_min <= lat_deg <= lat_max and lon_min <= lon_deg <= lon_max):
            errors.append(
                f"record {index} position ({lat_deg:.6f}, {lon_deg:.6f}) is "
                "outside the fitted track"
            )
            break
        altitude = message.values.get(2)
        if altitude is None or not (2500 <= int(altitude) <= 2560):
            errors.append(f"record {index} altitude raw value {altitude!r} is implausible")
            break

    if session is not None:
        values = session.values
        _require(values.get(5) == 1, errors, "session.sport is not running")
        _require(values.get(6) == 0, errors, "session.sub_sport is not generic")
        _require(values.get(0) == 0, errors, "session.event is not timer")
        _require(values.get(1) == 4, errors, "session.event_type is not stop_all")
        session_start = _as_int(values.get(2))
        session_end = _as_int(values.get(253))
        session_dist = _as_int(values.get(9))
        session_timer = _as_int(values.get(8))
        session_elapsed = _as_int(values.get(7))
        _require(session_start == record_ts[0], errors, "session.start_time mismatch")
        _require(session_end == record_ts[-1], errors, "session.timestamp mismatch")
        _require(session_dist == distance_cm, errors, "session.total_distance mismatch")
        _require(
            session_timer == duration_s * 1000,
            errors,
            "session.total_timer_time mismatch",
        )
        _require(
            session_elapsed == duration_s * 1000,
            errors,
            "session.total_elapsed_time mismatch",
        )
        _require(values.get(25) == 0, errors, "session.first_lap_index is not 0")
        _require(values.get(26) == 4, errors, "session.num_laps is not 4")
        _require(
            values.get(110) == "normal",
            errors,
            "session.sport_profile_name is not 'normal'",
        )
        avg_speed = _as_int(values.get(14))
        if session_dist and session_timer:
            expected = round(session_dist * 10000.0 / session_timer)
            _require(
                avg_speed is not None and abs(avg_speed - expected) <= 2,
                errors,
                f"session.avg_speed {avg_speed} != expected {expected}",
            )
        max_speed = _as_int(values.get(15))
        record_max = max(
            int(message.values.get(6))
            for message in records[1:]
            if message.values.get(6) is not None
        )
        _require(
            max_speed is not None and max_speed >= record_max,
            errors,
            "session.max_speed is below a record speed",
        )

    if activity is not None:
        values = activity.values
        _require(
            values.get(253) == record_ts[-1],
            errors,
            "activity.timestamp mismatch",
        )
        _require(
            values.get(5) == record_ts[-1] + 8 * 3600,
            errors,
            "activity.local_timestamp mismatch",
        )
        _require(
            values.get(0) == duration_s * 1000,
            errors,
            "activity.total_timer_time mismatch",
        )
        _require(values.get(1) == 1, errors, "activity.num_sessions is not 1")
        _require(values.get(2) == 0, errors, "activity.type is not manual")
        _require(values.get(3) == 26, errors, "activity.event is not activity")
        _require(values.get(4) == 1, errors, "activity.event_type is not stop")

    if laps:
        _require(laps[0].values.get(2) == record_ts[0], errors, "first lap start mismatch")
        _require(laps[-1].values.get(253) == record_ts[-1], errors, "last lap end mismatch")
        for index in range(1, len(laps)):
            _require(
                laps[index].values.get(2) == laps[index - 1].values.get(253),
                errors,
                f"lap {index} start does not match previous lap end",
            )
        lap_dist_sum = sum(int(lap.values.get(9, 0)) for lap in laps)
        lap_time_sum = sum(int(lap.values.get(8, 0)) for lap in laps)
        _require(
            lap_dist_sum == distance_cm,
            errors,
            f"lap distance sum {lap_dist_sum} != final record distance {distance_cm}",
        )
        _require(
            lap_time_sum == duration_s * 1000,
            errors,
            f"lap time sum {lap_time_sum} != duration {duration_s * 1000}",
        )
        for index, lap in enumerate(laps):
            values = lap.values
            lap_dist = int(values.get(9, 0))
            lap_timer = int(values.get(8, 0))
            lap_elapsed = int(values.get(7, 0))
            lap_moving = int(values.get(52, 0))
            _require(
                lap_dist > 0 and lap_timer > 0,
                errors,
                f"lap {index} has empty distance/time",
            )
            _require(
                lap_elapsed == lap_timer and lap_moving == lap_timer,
                errors,
                f"lap {index} elapsed/timer/moving mismatch",
            )
            _require(values.get(0) == 9, errors, f"lap {index} event is not lap")
            _require(values.get(1) == 1, errors, f"lap {index} event_type is not stop")
            expected_speed = round(lap_dist * 10000.0 / lap_timer)
            _require(
                int(values.get(13, 0)) == expected_speed,
                errors,
                f"lap {index} avg_speed mismatch",
            )
    # Filename / local date ---------------------------------------------------
    if start_ts is not None:
        local_start = fit_to_datetime(start_ts) + timedelta(hours=8)
        summary["local_start"] = local_start
        summary["date"] = local_start.date()
        summary["duration_s"] = duration_s
        summary["distance_m"] = distance_cm / 100.0
        summary["records"] = len(records)
        if check_filename:
            expected_name = f"activity_{local_start:%Y%m%d_%H%M%S}.fit"
            _require(
                info.path.name == expected_name,
                errors,
                f"filename {info.path.name!r} != expected {expected_name!r}",
            )
        if window_start and window_end:
            _require(
                window_start <= local_start.date() <= window_end,
                errors,
                f"local date {local_start.date()} is outside "
                f"{window_start}..{window_end}",
            )

    summary["errors"] = len(errors)
    return errors, summary


# ---------------------------------------------------------------------------
# Batch validation
# ---------------------------------------------------------------------------


@dataclass
class VerifyReport:
    directory: Path
    files: list[Path]
    errors: list[str]
    summaries: list[dict[str, Any]]
    dates: list[date]
    stats: dict[str, Any]
    early: bool = False

    @property
    def passed(self) -> bool:
        return not self.errors


def verify_batch(
    directory: Path,
    *,
    sample_fingerprint: tuple | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    expected_count: int | None = 30,
    check_manifest: bool = True,
    check_filename: bool = True,
    check_window: bool = True,
) -> VerifyReport:
    directory = Path(directory)
    files = sorted(directory.glob("activity_*.fit"))
    if not files:
        return VerifyReport(
            directory=directory,
            files=[],
            errors=[f"no activity_*.fit files in {directory}"],
            summaries=[],
            dates=[],
            stats={},
            early=True,
        )
    if expected_count is not None and len(files) != expected_count:
        return VerifyReport(
            directory=directory,
            files=files,
            errors=[f"expected {expected_count} files, found {len(files)}"],
            summaries=[],
            dates=[],
            stats={},
            early=True,
        )

    all_errors: list[str] = []
    summaries: list[dict[str, Any]] = []
    dates_seen: dict[date, str] = {}
    for path in files:
        try:
            info = parse_fit(path)
        except Exception as exc:  # noqa: BLE001 - report and continue
            all_errors.append(f"{path.name}: parse error: {exc}")
            continue
        errors, summary = validate_file(
            info,
            sample_fingerprint=sample_fingerprint,
            window_start=window_start,
            window_end=window_end,
            check_filename=check_filename,
        )
        all_errors.extend(f"{path.name}: {message}" for message in errors)
        summaries.append(summary)
        local_day = summary.get("date")
        if local_day is not None:
            if local_day in dates_seen:
                all_errors.append(
                    f"{path.name}: duplicate local date {local_day} "
                    f"(also {dates_seen[local_day]})"
                )
            else:
                dates_seen[local_day] = path.name

    if check_window and window_start is None and window_end is None and dates_seen:
        ordered_dates = sorted(dates_seen)
        span_days = (ordered_dates[-1] - ordered_dates[0]).days + 1
        today = datetime.now(LOCAL_TZ).date()
        if ordered_dates[-1] > today:
            all_errors.append(
                f"batch: latest local date {ordered_dates[-1]} is in the future"
            )
        if span_days > 90:
            all_errors.append(
                f"batch: date span {span_days} days exceeds the 90-day window"
            )

    if check_manifest:
        manifest = directory / "manifest.csv"
        if manifest.exists():
            try:
                with manifest.open("r", encoding="utf-8-sig", newline="") as handle:
                    rows = list(csv.DictReader(handle))
                if expected_count is not None and len(rows) != expected_count:
                    all_errors.append(
                        f"manifest.csv: expected {expected_count} rows, found {len(rows)}"
                    )
                manifest_names = {row.get("file", "") for row in rows}
                actual_names = {path.name for path in files}
                if manifest_names != actual_names:
                    all_errors.append(
                        "manifest.csv: file list does not match the directory"
                    )
                by_name = {summary["file"]: summary for summary in summaries}
                for row in rows:
                    summary = by_name.get(row.get("file", ""))
                    if summary is None:
                        continue
                    try:
                        if int(row.get("duration_s", "0")) != int(
                            summary.get("duration_s", -1)
                        ):
                            all_errors.append(
                                f"manifest.csv: duration mismatch for {row.get('file')}"
                            )
                        manifest_distance = round(
                            float(row.get("distance_m", "0")) * 100.0
                        )
                        if manifest_distance != round(
                            float(summary.get("distance_m", 0.0)) * 100.0
                        ):
                            all_errors.append(
                                f"manifest.csv: distance mismatch for {row.get('file')}"
                            )
                    except (TypeError, ValueError):
                        all_errors.append(
                            f"manifest.csv: malformed row for {row.get('file')}"
                        )
            except Exception as exc:  # noqa: BLE001
                all_errors.append(f"manifest.csv: could not read: {exc}")
        else:
            all_errors.append("manifest.csv is missing")

    dates: list[date] = []
    stats: dict[str, Any] = {}
    if summaries and all(
        "duration_s" in summary
        and "distance_m" in summary
        and "date" in summary
        and "records" in summary
        for summary in summaries
    ):
        durations = [summary["duration_s"] for summary in summaries]
        distances = [summary["distance_m"] for summary in summaries]
        dates = sorted(summary["date"] for summary in summaries)
        stats = {
            "files": len(files),
            "duration_min": min(durations),
            "duration_max": max(durations),
            "duration_avg": sum(durations) / len(durations),
            "distance_min": min(distances),
            "distance_max": max(distances),
            "distance_avg": sum(distances) / len(distances),
            "records_min": min(summary["records"] for summary in summaries),
            "records_max": max(summary["records"] for summary in summaries),
            "total_km": sum(distances) / 1000.0,
            "total_s": sum(durations),
        }

    return VerifyReport(
        directory=directory,
        files=files,
        errors=all_errors,
        summaries=summaries,
        dates=dates,
        stats=stats,
    )


def format_report(report: VerifyReport) -> str:
    """Human-readable PASS/FAIL block (same text the CLI has always printed)."""
    if report.passed:
        stats = report.stats
        dates = report.dates
        return "\n".join(
            [
                "PASS",
                f"  files: {stats['files']}",
                f"  dates: {dates[0]} .. {dates[-1]} ({len(set(dates))} unique)",
                "  duration: "
                f"{stats['duration_min']}..{stats['duration_max']} s "
                f"(avg {stats['duration_avg']:.0f} s)",
                "  distance: "
                f"{stats['distance_min']:.0f}..{stats['distance_max']:.0f} m "
                f"(avg {stats['distance_avg']:.0f} m)",
                f"  records/file: {stats['records_min']}..{stats['records_max']}",
                f"  total: {stats['total_km']:.2f} km, "
                f"{stats['total_s'] // 3600}h{stats['total_s'] % 3600 // 60:02d}m",
            ]
        )
    if report.early and report.errors:
        return f"FAIL: {report.errors[0]}"
    lines = [f"FAIL: {len(report.errors)} problem(s)"]
    lines.extend(f"  - {message}" for message in report.errors[:100])
    if len(report.errors) > 100:
        lines.append(f"  ... and {len(report.errors) - 100} more")
    return "\n".join(lines)


def verify_dir(
    directory: Path,
    *,
    sample_fingerprint: tuple | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    expected_count: int = 30,
    check_manifest: bool = True,
    check_filename: bool = True,
    check_window: bool = True,
) -> int:
    report = verify_batch(
        directory,
        sample_fingerprint=sample_fingerprint,
        window_start=window_start,
        window_end=window_end,
        expected_count=expected_count,
        check_manifest=check_manifest,
        check_filename=check_filename,
        check_window=check_window,
    )
    print(format_report(report))
    return 0 if report.passed else 1


def sample_fingerprint_from(samples_dir: Path) -> tuple | None:
    """Return the definition fingerprint from the first reference FIT."""
    files = sorted(Path(samples_dir).glob("*.fit"))
    if not files:
        return None
    return parse_fit(files[0]).fingerprint


# ---------------------------------------------------------------------------
# Self-test against the bundled (synthetic) reference fixtures
# ---------------------------------------------------------------------------

# The public repository ships three generated fixtures instead of the real
# Keep exports, so no personal activity data is published.  The definitions
# they use were derived from the real exports (see README / 使用说明.md).
KNOWN_CRCS = {
    "activity_20251111_181933.fit": (0x074B, 0xD49A),
    "activity_20251119_173312.fit": (0x21F9, 0xA515),
    "activity_20251204_181924.fit": (0xC0D1, 0x829C),
}

SAMPLE_COUNTS = {
    "activity_20251111_181933.fit": 283,
    "activity_20251119_173312.fit": 272,
    "activity_20251204_181924.fit": 290,
}


def self_test(samples_dir: Path) -> tuple[int, tuple | None]:
    files = sorted(samples_dir.glob("*.fit"))
    if not files:
        print(f"FAIL: no .fit files in {samples_dir}")
        return 1, None
    failures = 0
    fingerprint: tuple | None = None
    print(f"self-test against {len(files)} fixture file(s)")
    for path in files:
        try:
            info = parse_fit(path)
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL {path.name}: {exc}")
            failures += 1
            continue
        expected = KNOWN_CRCS.get(path.name)
        if expected is not None:
            if (info.header_crc, info.file_crc) != expected:
                print(
                    f"  FAIL {path.name}: CRC {info.header_crc:04x}/{info.file_crc:04x} "
                    f"!= known {expected[0]:04x}/{expected[1]:04x}"
                )
                failures += 1
                continue
        if info.header_crc != info.computed_header_crc:
            print(f"  FAIL {path.name}: header CRC does not verify")
            failures += 1
            continue
        if info.file_crc != info.computed_file_crc:
            print(f"  FAIL {path.name}: file CRC does not verify")
            failures += 1
            continue
        counts = {
            "file_id": len(info.by_global(MSG_FILE_ID)),
            "device_info": len(info.by_global(MSG_DEVICE_INFO)),
            "sport": len(info.by_global(MSG_SPORT)),
            "event": len(info.by_global(MSG_EVENT)),
            "record": len(info.by_global(MSG_RECORD)),
            "lap": len(info.by_global(MSG_LAP)),
            "session": len(info.by_global(MSG_SESSION)),
            "activity": len(info.by_global(MSG_ACTIVITY)),
        }
        expected_records = SAMPLE_COUNTS.get(path.name)
        ok = (
            counts["file_id"] == 1
            and counts["device_info"] == 1
            and counts["sport"] == 1
            and counts["session"] == 1
            and counts["activity"] == 1
            and counts["lap"] == 4
            and (expected_records is None or counts["record"] == expected_records)
        )
        if not ok:
            print(f"  FAIL {path.name}: unexpected message counts {counts}")
            failures += 1
            continue
        if fingerprint is None:
            fingerprint = info.fingerprint
        print(
            f"  ok   {path.name}: {counts['record']} records, {counts['lap']} laps, "
            f"CRC {info.header_crc:04x}/{info.file_crc:04x}"
        )
    if failures:
        print(f"FAIL: {failures} self-test problem(s)")
        return 1, fingerprint
    print("PASS: parser and CRC agree with the bundled reference fixtures")
    return 0, fingerprint


# ---------------------------------------------------------------------------
# Optional preview
# ---------------------------------------------------------------------------


def render_preview(
    directory: Path,
    out_path: Path,
    samples_dir: Path | None = None,
) -> int:
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError:
        print("preview skipped: Pillow is not installed")
        return 0

    generated_points: list[tuple[float, float]] = []
    polyline: list[tuple[float, float]] = []
    generated_files = sorted(directory.glob("activity_*.fit"))
    if not generated_files:
        print("preview skipped: no generated files")
        return 0
    for index, path in enumerate(generated_files):
        info = parse_fit(path)
        points = []
        for message in info.by_global(MSG_RECORD):
            lat = message.values.get(0)
            lon = message.values.get(1)
            if lat is None or lon is None:
                continue
            x = (lon / (2**31) * 180.0 - TRACK_CENTER_LON) * M_PER_DEG_LON
            y = (lat / (2**31) * 180.0 - TRACK_CENTER_LAT) * M_PER_DEG_LAT
            points.append((x, y))
        generated_points.extend(points)
        if index == 0:
            polyline = points

    sample_points: list[tuple[float, float]] = []
    if samples_dir and samples_dir.exists():
        for path in sorted(samples_dir.glob("*.fit")):
            info = parse_fit(path)
            for message in info.by_global(MSG_RECORD):
                lat = message.values.get(0)
                lon = message.values.get(1)
                if lat is None or lon is None:
                    continue
                x = (lon / (2**31) * 180.0 - TRACK_CENTER_LON) * M_PER_DEG_LON
                y = (lat / (2**31) * 180.0 - TRACK_CENTER_LAT) * M_PER_DEG_LAT
                sample_points.append((x, y))

    x_min, x_max = -(TRACK_RADIUS + 8.0), (TRACK_RADIUS + 8.0)
    y_min, y_max = -(TRACK_HALF_STRAIGHT + TRACK_RADIUS + 8.0), (
        TRACK_HALF_STRAIGHT + TRACK_RADIUS + 8.0
    )
    scale = 3.0
    margin = 24
    width = int((x_max - x_min) * scale) + 2 * margin
    height = int((y_max - y_min) * scale) + 2 * margin

    def to_pixel(x: float, y: float) -> tuple[int, int]:
        px = margin + (x - x_min) * scale
        py = height - margin - (y - y_min) * scale
        return int(round(px)), int(round(py))

    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)

    for x, y in sample_points:
        px, py = to_pixel(x, y)
        draw.ellipse((px - 1, py - 1, px + 1, py + 1), fill=(170, 170, 170))
    if len(polyline) >= 2:
        draw.line(
            [to_pixel(x, y) for x, y in polyline],
            fill=(40, 90, 200),
            width=1,
        )
    for x, y in generated_points:
        px, py = to_pixel(x, y)
        draw.point((px, py), fill=(40, 90, 200))
    if polyline:
        px, py = to_pixel(*polyline[0])
        draw.ellipse((px - 4, py - 4, px + 4, py + 4), outline=(0, 150, 0), width=2)
        draw.text((px + 6, py - 6), "start", fill=(0, 120, 0))
    draw.text((6, 6), "KeepBreaker track preview", fill=(0, 0, 0))
    draw.text((6, 20), "gray: reference fixtures  blue: generated", fill=(70, 70, 70))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(out_path)
    print(f"wrote preview: {out_path}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate KeepBreaker FIT output.")
    parser.add_argument("--dir", default=None, help="directory with generated FIT files")
    parser.add_argument("--samples", default="samples", help="reference FIT directory")
    parser.add_argument("--self-test", action="store_true", help="verify reference FITs")
    parser.add_argument("--preview", default=None, help="write a track preview PNG")
    parser.add_argument("--expected-count", type=int, default=30)
    parser.add_argument("--window-start", default=None, help="YYYY-MM-DD")
    parser.add_argument("--window-end", default=None, help="YYYY-MM-DD")
    parser.add_argument("--no-window", action="store_true", help="skip date window check")
    parser.add_argument("--no-manifest", action="store_true", help="skip manifest check")
    parser.add_argument(
        "--skip-structure",
        action="store_true",
        help="skip comparison with reference definitions",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.dir is None and not args.self_test and not args.preview:
        parser.print_help()
        return 2

    sample_fingerprint: tuple | None = None
    if args.self_test:
        code, sample_fingerprint = self_test(Path(args.samples))
        if code != 0:
            return code
        if args.dir is None:
            return 0

    window_start = window_end = None
    if not args.no_window and args.dir is not None:
        if args.window_start or args.window_end:
            window_start = (
                date.fromisoformat(args.window_start)
                if args.window_start
                else None
            )
            window_end = (
                date.fromisoformat(args.window_end) if args.window_end else None
            )
            if window_start is None or window_end is None:
                print("FAIL: both --window-start and --window-end are required")
                return 1

    exit_code = 0
    if args.dir is not None:
        exit_code = verify_dir(
            Path(args.dir),
            sample_fingerprint=None if args.skip_structure else sample_fingerprint,
            window_start=window_start,
            window_end=window_end,
            expected_count=args.expected_count,
            check_manifest=not args.no_manifest,
            check_window=not args.no_window,
        )

    if args.preview:
        samples = Path(args.samples) if Path(args.samples).exists() else None
        render_preview(Path(args.dir or "output"), Path(args.preview), samples)

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
