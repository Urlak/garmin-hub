"""Offline unit tests for zero-GPS FIT activity parsing."""

from __future__ import annotations

import datetime as dt
import io
import json
import unittest
import zipfile
from typing import Any
from unittest import mock

import fitdecode

from garmin_hub.fit_parser import FIT_PARSER_VERSION, extract_fit_bytes, parse_fit_activity


def _fake_fit_header() -> bytes:
    return b"\x0e\x20\x00\x00\x00\x00\x00\x00.FIT\x00\x00"


def _zip_single(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, data)
    return buf.getvalue()


class _FakeDataMsg(fitdecode.FitDataMessage):
    def __init__(self, name: str, fields: dict[str, Any]) -> None:
        self._fake_name = name
        self._fake_fields = fields

    @property
    def name(self) -> str:  # type: ignore[override]
        return self._fake_name

    def get_value(self, field_name: str | int, *, idx: int = 0, fallback: Any = None) -> Any:  # type: ignore[override]
        return self._fake_fields.get(field_name, fallback)


class _FakeFitReader:
    def __init__(self, frames: list[Any]) -> None:
        self._frames = frames

    def __enter__(self) -> _FakeFitReader:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def __iter__(self):
        return iter(self._frames)


class TestFitParser(unittest.TestCase):
    def test_extract_fit_bytes_handles_zip_raw_and_non_fit(self) -> None:
        fit_hdr = _fake_fit_header()
        self.assertEqual(extract_fit_bytes(fit_hdr), fit_hdr)
        self.assertEqual(extract_fit_bytes(_zip_single("12345_ACTIVITY.fit", fit_hdr)), fit_hdr)
        self.assertIsNone(extract_fit_bytes(_zip_single("route.gpx", b"<gpx></gpx>")))
        self.assertIsNone(extract_fit_bytes(b"not-a-fit"))
        self.assertIsNone(extract_fit_bytes(b""))

    def test_parse_running_fit_zero_gps_drift_split_and_laps(self) -> None:
        t0 = dt.datetime(2026, 12, 25, 13, 0, 0, tzinfo=dt.UTC)
        frames: list[Any] = []
        # 24 records with a 120s pause in the middle (must not bloat active_min)
        for i in range(24):
            pause_offset = 120 if i >= 12 else 0
            hr = 148 if i < 12 else 155
            spd = 2.4 if i < 12 else 2.7  # +12.5% -> negative split
            frames.append(
                _FakeDataMsg(
                    "record",
                    {
                        "timestamp": t0 + dt.timedelta(seconds=i * 10 + pause_offset),
                        "heart_rate": hr,
                        "enhanced_speed": spd,
                        "enhanced_altitude": 10.0 + i * 0.5,
                        "cadence": 79 if i < 12 else 76,  # doubled -> 158 vs 152 (-6 spm)
                        "power": 300 if i < 12 else 290,  # -10 W
                        "stance_time": 280.0 if i < 12 else 295.0,  # +15 ms
                        "step_length": 920.0 if i < 12 else 880.0,  # mm -> 92 vs 88 (-4 cm)
                        "position_lat": 360000000,  # MUST be ignored
                        "position_long": -970000000,  # MUST be ignored
                    },
                )
            )
        frames.append(
            _FakeDataMsg("lap", {"total_timer_time": 600.0, "total_distance": 1000.0, "avg_heart_rate": 148, "avg_speed": 2.4, "avg_power": 295})
        )
        frames.append(
            _FakeDataMsg("lap", {"total_timer_time": 550.0, "total_distance": 1000.0, "avg_heart_rate": 155, "avg_speed": 2.7, "avg_power": 310})
        )
        blob = _zip_single("run.fit", _fake_fit_header())
        with mock.patch("garmin_hub.fit_parser.fitdecode.FitReader", return_value=_FakeFitReader(frames)):
            parsed = parse_fit_activity(blob, activity_type="running", max_points=12)

        assert parsed is not None
        self.assertEqual(parsed["parser_version"], FIT_PARSER_VERSION)
        self.assertEqual(parsed["x_axis"], "active_min")
        self.assertLessEqual(len(parsed["series"]["t_min"]), 12)
        # Active time skips 120s pause: 23 * 10s = 230s (~3.8m)
        self.assertLess(parsed["series"]["t_min"][-1], 4.5)
        self.assertEqual(parsed["series"]["cadence"][0], 158)
        self.assertEqual(parsed["insights"]["pace_split"], "negative")
        self.assertEqual(parsed["insights"]["hr_drift_bpm"], 7)
        self.assertEqual(parsed["insights"]["cadence_drift_spm"], -6)
        self.assertEqual(parsed["insights"]["stride_drift_cm"], -4.0)
        self.assertEqual(parsed["insights"]["gct_drift_ms"], 15.0)
        self.assertEqual(parsed["insights"]["power_drift_w"], -10)
        self.assertEqual(len(parsed["laps"]), 2)

        dumped = json.dumps(parsed)
        self.assertNotIn("position_lat", dumped)
        self.assertNotIn("position_long", dumped)
        self.assertNotIn("360000000", dumped)
        self.assertNotIn("-970000000", dumped)

    def test_parse_strength_fit_sets_intervals_and_rest(self) -> None:
        t0 = dt.datetime(2026, 12, 26, 10, 0, 0, tzinfo=dt.UTC)
        frames: list[Any] = [
            _FakeDataMsg("record", {"timestamp": t0, "heart_rate": 110}),
            _FakeDataMsg("record", {"timestamp": t0 + dt.timedelta(seconds=20), "heart_rate": 136}),
            _FakeDataMsg("record", {"timestamp": t0 + dt.timedelta(seconds=40), "heart_rate": 144}),
            _FakeDataMsg("record", {"timestamp": t0 + dt.timedelta(seconds=90), "heart_rate": 108}),
            _FakeDataMsg(
                "set",
                {
                    "set_type": "active",
                    "start_time": t0 + dt.timedelta(seconds=10),
                    "duration": 35.0,
                    "repetitions": 10,
                    "weight": 40.0,
                    "category": ("bench_press", "unknown"),
                },
            ),
            _FakeDataMsg(
                "set",
                {
                    "set_type": "rest",
                    "start_time": t0 + dt.timedelta(seconds=45),
                    "duration": 60.0,
                },
            ),
        ]
        blob = _zip_single("strength.fit", _fake_fit_header())
        with mock.patch("garmin_hub.fit_parser.fitdecode.FitReader", return_value=_FakeFitReader(frames)):
            parsed = parse_fit_activity(blob, activity_type="strength_training")

        assert parsed is not None
        self.assertEqual(parsed["x_axis"], "elapsed_min")
        self.assertEqual(len(parsed["active_intervals"]), 1)
        self.assertEqual(len(parsed["sets"]), 1)
        s0 = parsed["sets"][0]
        self.assertEqual(s0["category"], "Bench press")
        self.assertEqual(s0["reps"], 10)
        self.assertEqual(s0["weight_kg"], 40.0)
        self.assertEqual(s0["rest_after_s"], 60.0)
        self.assertEqual(s0["avg_hr"], 140)

        from garmin_hub.fit_parser import _clean_category

        self.assertEqual(_clean_category(27), "Sit up")
        self.assertEqual(_clean_category("8"), "Deadlift")


if __name__ == "__main__":
    unittest.main()
