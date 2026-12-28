"""Deterministic annual Year in Review analytics, compact LLM digest, and narrative generator."""

from __future__ import annotations

import calendar
import datetime as dt
import json
import re
import sqlite3
import statistics
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx

from garmin_hub.analytics import (
    _as_float,
    _easy_hard_from_zones,
    _normalize_pr_sport,
    compute_activity_hrr,
    compute_activity_load,
    compute_activity_prs,
    compute_data_coverage,
    compute_sport_hrr_summary,
    enrich_activity,
    is_training_activity,
)
from garmin_hub.config import Settings
from garmin_hub.db import (
    insert_llm_run,
    load_hr_meta_and_resting,
    load_hr_values_for_dates,
    next_date_iso,
    upsert_year_review_ai,
    upsert_year_review_stats,
    user_today,
)
from garmin_hub.llm import call_llm
from garmin_hub.snapshot import ACTIVITY_SNAPSHOT_FIELDS, DAILY_SERIES_FIELDS, load_hr_zone_bounds

MONTH_LABELS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
YEAR_REVIEW_STATS_VERSION = 3

HrrLoader = Callable[[sqlite3.Connection, list[Any]], dict[str, dict[str, Any] | None]]


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_mean(values: Sequence[float]) -> float | None:
    return (sum(values) / len(values)) if values else None


def _safe_median(values: Sequence[float]) -> float | None:
    return float(statistics.median(values)) if values else None


def _extract_vo2(row: Mapping[str, Any]) -> float | None:
    for key in ("vo2_max_generic", "vo2_max_running", "vo2_max_cycling"):
        val = _as_float(row.get(key))
        if val is not None and val > 0:
            return val
    return None


def _month_of(date_iso: str) -> int | None:
    if len(date_iso) < 7:
        return None
    try:
        m = int(date_iso[5:7])
    except ValueError:
        return None
    return m if 1 <= m <= 12 else None


def _local_bedtime_axis_min(raw_ts: Any) -> float | None:
    """Map local sleep_start_ts (s or ms) onto a contiguous 18:00-anchored axis (0..1440)."""
    val = _as_float(raw_ts)
    if val is None or val <= 0:
        return None
    ts_s = val / 1000.0 if abs(val) > 1e11 else val
    try:
        parsed = dt.datetime.fromtimestamp(ts_s, tz=dt.UTC)
    except (OverflowError, OSError, ValueError):
        return None
    clock_min = parsed.hour * 60 + parsed.minute + parsed.second / 60.0
    return (clock_min - 18 * 60) % 1440.0


def _default_hrr_loader(conn: sqlite3.Connection, rows: list[Any]) -> dict[str, dict[str, Any] | None]:
    if not rows:
        return {}
    row_dates = [str(r["date_iso"]) for r in rows if r["date_iso"]]
    hr_meta, resting_map = load_hr_meta_and_resting(conn, row_dates)
    hr_dates_needed: set[str] = set()
    for r in rows:
        d_iso = str(r["date_iso"] or "")
        d_next = next_date_iso(d_iso) or ""
        if d_iso and d_iso in hr_meta:
            hr_dates_needed.add(d_iso)
        if d_next and d_next in hr_meta:
            hr_dates_needed.add(d_next)
    hr_values_map = load_hr_values_for_dates(conn, sorted(hr_dates_needed)) if hr_dates_needed else {}
    out: dict[str, dict[str, Any] | None] = {}
    for r in rows:
        r_dict = dict(r)
        d_iso = str(r_dict.get("date_iso") or "")
        d_next = next_date_iso(d_iso) or ""
        merged = list(hr_values_map.get(d_iso, ()))
        if d_next and d_next in hr_values_map:
            merged.extend(hr_values_map[d_next])
        out[str(r_dict["activity_id"])] = compute_activity_hrr(
            r_dict,
            merged or None,
            resting_hr=resting_map.get(d_iso),
        )
    return out


def _year_unavailable_domains(
    daily_dicts: Sequence[Mapping[str, Any]],
    vo2_dicts: Sequence[Mapping[str, Any]],
    enriched_activities: Sequence[Mapping[str, Any]],
    *,
    coverage_today: dt.date,
) -> list[str]:
    base = compute_data_coverage(daily_dicts, vo2_dicts, enriched_activities, today=coverage_today)
    unavailable = set(base.get("unavailable_domains") or ())
    # For full-year reviews, treat a domain as available if it exists anywhere in the year (not only last 30d).
    checks: dict[str, bool] = {
        "sleep": any(r.get("sleep_seconds") is not None for r in daily_dicts),
        "hrv": any(r.get("hrv_last_night") is not None for r in daily_dicts),
        "resting_hr": any(r.get("resting_hr") is not None for r in daily_dicts),
        "body_battery": any(
            r.get("body_battery_high") is not None or r.get("body_battery_latest") is not None
            for r in daily_dicts
        ),
        "stress": any(r.get("stress_avg") is not None for r in daily_dicts),
        "steps": any(r.get("steps") is not None for r in daily_dicts),
        "weight": any((w := _as_float(r.get("weight_kg"))) is not None and w > 0 for r in daily_dicts),
        "vo2_max": any(_extract_vo2(r) is not None for r in vo2_dicts),
        "activities": len(enriched_activities) > 0,
    }
    for domain, present in checks.items():
        if present:
            unavailable.discard(domain)
        else:
            unavailable.add(domain)
    return sorted(unavailable)


def _compute_load_levels(daily_load: Mapping[str, float]) -> tuple[float, float, float]:
    positives = sorted(v for v in daily_load.values() if v > 0)
    if len(positives) >= 8:
        n = len(positives)
        return (
            positives[int(n * 0.25)],
            positives[int(n * 0.50)],
            positives[int(n * 0.75)],
        )
    return (20.0, 50.0, 90.0)


def _level_from_load(val: float | None, q1: float, q2: float, q3: float) -> int:
    if val is None or val <= 0:
        return 0
    if val < q1:
        return 1
    if val < q2:
        return 2
    if val < q3:
        return 3
    return 4


def _level_from_sleep(sleep_h: float | None) -> int:
    if sleep_h is None or sleep_h <= 0:
        return 0
    if sleep_h < 6.0:
        return 1
    if sleep_h < 7.0:
        return 2
    if sleep_h < 8.0:
        return 3
    return 4


def _level_from_bb(bb: int | None) -> int:
    if bb is None or bb <= 0:
        return 0
    if bb < 50:
        return 1
    if bb < 70:
        return 2
    if bb < 85:
        return 3
    return 4


def _format_sport_label(sport: str) -> str:
    cleaned = re.sub(r"_v\d+$", "", (sport or "").strip().lower())
    return (cleaned or sport or "other").replace("_", " ").title()


def _compute_shifts(monthly: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    specs = (
        ("rhr", "rhr_median", "Resting HR", "bpm", "lower_better", 1.5, 0),
        ("hrv", "hrv_median", "HRV", "ms", "higher_better", 2.5, 0),
        ("sleep", "sleep_hours_avg", "Sleep", "h", "higher_better", 0.2, 1),
        ("weight", "weight_kg_avg", "Weight", "kg", "neutral", 0.5, 1),
        ("vo2_max", "vo2_max_latest", "VO2 max", "", "higher_better", 0.8, 1),
        ("hrr", "hrr_2m_median", "HR Recovery", "bpm", "higher_better", 2.5, 0),
    )
    shifts: list[dict[str, Any]] = []
    for metric, key, label, unit, polarity, threshold, decimals in specs:
        populated = [
            (str(m["label"]), float(m[key]))
            for m in monthly
            if m.get(key) is not None and not isinstance(m.get(key), bool)
        ]
        if len(populated) < 2:
            continue
        k = min(3, len(populated) // 2)
        early = populated[:k]
        late = populated[-k:]
        start_val = sum(v for _, v in early) / len(early)
        end_val = sum(v for _, v in late) / len(late)
        delta = end_val - start_val
        if polarity == "neutral":
            direction = "neutral"
        elif abs(delta) < threshold:
            direction = "steady"
        elif polarity == "higher_better":
            direction = "improving" if delta > 0 else "declining"
        else:
            direction = "improving" if delta < 0 else "declining"
        start_lbl = early[0][0] if len(early) == 1 else f"{early[0][0]}–{early[-1][0]}"
        end_lbl = late[0][0] if len(late) == 1 else f"{late[0][0]}–{late[-1][0]}"
        start_disp = round(start_val, decimals) if decimals > 0 else int(round(start_val))
        end_disp = round(end_val, decimals) if decimals > 0 else int(round(end_val))
        delta_disp = round(end_disp - start_disp, decimals) if decimals > 0 else int(end_disp - start_disp)
        shifts.append(
            {
                "metric": metric,
                "label": label,
                "unit": unit,
                "start": start_disp,
                "end": end_disp,
                "delta": delta_disp,
                "direction": direction,
                "note": f"{start_lbl} → {end_lbl}",
            }
        )
    return shifts


def _compute_streaks(
    training_dates: Sequence[dt.date],
    daily_by_date: Mapping[str, Mapping[str, Any]],
) -> tuple[int, int, int]:
    # Longest consecutive ISO week streak with >= 1 training session.
    iso_weeks = sorted({(d.isocalendar().year, d.isocalendar().week) for d in training_dates})
    longest_week_streak = 0
    cur_week_streak = 0
    prev_monday: dt.date | None = None
    for iso_year, iso_week in iso_weeks:
        monday = dt.date.fromisocalendar(iso_year, iso_week, 1)
        if prev_monday is not None and (monday - prev_monday).days == 7:
            cur_week_streak += 1
        else:
            cur_week_streak = 1
        prev_monday = monday
        if cur_week_streak > longest_week_streak:
            longest_week_streak = cur_week_streak

    # Longest consecutive daily step-goal streak.
    longest_step_streak = 0
    cur_step_streak = 0
    prev_step_date: dt.date | None = None
    for d_iso in sorted(daily_by_date.keys()):
        row = daily_by_date[d_iso]
        steps = _as_float(row.get("steps"))
        goal = _as_float(row.get("step_goal"))
        if steps is not None and goal is not None and goal > 0 and steps >= goal:
            cur_date = dt.date.fromisoformat(d_iso)
            if prev_step_date is not None and (cur_date - prev_step_date).days == 1:
                cur_step_streak += 1
            else:
                cur_step_streak = 1
            prev_step_date = cur_date
            if cur_step_streak > longest_step_streak:
                longest_step_streak = cur_step_streak
        else:
            cur_step_streak = 0
            prev_step_date = None

    # Longest rest gap between consecutive training sessions (excluding 0-day same-day pairs).
    unique_t_dates = sorted(set(training_dates))
    longest_rest_gap = 0
    for i in range(1, len(unique_t_dates)):
        gap = (unique_t_dates[i] - unique_t_dates[i - 1]).days - 1
        if gap > longest_rest_gap:
            longest_rest_gap = gap

    return longest_week_streak, longest_step_streak, longest_rest_gap


def _compute_seasons(
    monthly: Sequence[Mapping[str, Any]],
    training_dates: Sequence[dt.date],
    daily_by_date: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    populated = [m for m in monthly if int(m.get("days") or 0) >= 5]
    if not populated:
        populated = [m for m in monthly if int(m.get("days") or 0) > 0]

    best_month: dict[str, Any] | None = None
    toughest_month: dict[str, Any] | None = None
    most_active_month: dict[str, Any] | None = None

    if populated:
        # Rank recovery balance across populated months using normalized z-like min-max ranks.
        def _norm_scores(values: list[float | None], *, higher_better: bool) -> list[float | None]:
            valid = [v for v in values if v is not None]
            if len(valid) < 2:
                return [None] * len(values)
            lo, hi = min(valid), max(valid)
            if hi - lo <= 1e-9:
                return [0.5 if v is not None else None for v in values]
            out: list[float | None] = []
            for v in values:
                if v is None:
                    out.append(None)
                else:
                    s = (v - lo) / (hi - lo)
                    out.append(s if higher_better else (1.0 - s))
            return out

        bb_s = _norm_scores([m.get("bb_high_avg") for m in populated], higher_better=True)
        sl_s = _norm_scores([m.get("sleep_hours_avg") for m in populated], higher_better=True)
        hrv_s = _norm_scores([m.get("hrv_median") for m in populated], higher_better=True)
        st_s = _norm_scores([m.get("stress_avg") for m in populated], higher_better=False)

        scored: list[tuple[float, Mapping[str, Any]]] = []
        for idx, m in enumerate(populated):
            parts = [p for p in (bb_s[idx], sl_s[idx], hrv_s[idx], st_s[idx]) if p is not None]
            if parts:
                scored.append((sum(parts) / len(parts), m))
        if scored:
            scored.sort(key=lambda pair: pair[0], reverse=True)
            top = scored[0][1]
            reason_parts: list[str] = []
            if top.get("bb_high_avg") is not None:
                reason_parts.append(f"Body Battery {top['bb_high_avg']}")
            if top.get("sleep_hours_avg") is not None:
                reason_parts.append(f"{top['sleep_hours_avg']:.1f}h sleep")
            if top.get("hrv_median") is not None:
                reason_parts.append(f"HRV {top['hrv_median']} ms")
            best_month = {
                "month": int(top["month"]),
                "label": str(top["label"]),
                "reason": " · ".join(reason_parts) or "Strongest recovery balance",
            }
            if len(scored) >= 2:
                bot = scored[-1][1]
                t_parts: list[str] = []
                if bot.get("stress_avg") is not None:
                    t_parts.append(f"stress {bot['stress_avg']}")
                if bot.get("bb_high_avg") is not None:
                    t_parts.append(f"Body Battery {bot['bb_high_avg']}")
                if bot.get("sleep_hours_avg") is not None:
                    t_parts.append(f"{bot['sleep_hours_avg']:.1f}h sleep")
                toughest_month = {
                    "month": int(bot["month"]),
                    "label": str(bot["label"]),
                    "reason": " · ".join(t_parts) or "Highest recovery strain",
                }

        has_any_load = any(float(m.get("training_load_total") or 0.0) > 0.0 for m in populated)
        if has_any_load:
            active_key = lambda m: (
                float(m.get("training_load_total") or 0.0),
                int(m.get("workout_count") or 0),
                float(m.get("steps_avg") or 0.0),
            )
        else:
            active_key = lambda m: (
                int(m.get("workout_count") or 0),
                float(m.get("steps_avg") or 0.0),
            )
        top_active = max(populated, key=active_key)
        most_active_month = {
            "month": int(top_active["month"]),
            "label": str(top_active["label"]),
            "load": round(float(top_active.get("training_load_total") or 0.0), 1),
            "workouts": int(top_active.get("workout_count") or 0),
            "steps_avg": top_active.get("steps_avg"),
        }

    week_streak, step_streak, rest_gap = _compute_streaks(training_dates, daily_by_date)
    return {
        "best_month": best_month,
        "most_active_month": most_active_month,
        "toughest_month": toughest_month,
        "longest_workout_week_streak": week_streak,
        "longest_step_goal_streak": step_streak,
        "longest_rest_gap_days": rest_gap,
    }


def _compute_patterns(
    daily_by_date: Mapping[str, Mapping[str, Any]],
    daily_load: Mapping[str, float],
    training_dates: Sequence[dt.date],
    unavailable_domains: Sequence[str],
) -> dict[str, Any]:
    unavail = set(unavailable_domains)
    wd_steps: list[float] = []
    we_steps: list[float] = []
    wd_sleep: list[float] = []
    we_sleep: list[float] = []
    wd_stress: list[float] = []
    we_stress: list[float] = []
    wd_bed: list[float] = []
    we_bed: list[float] = []
    wd_days = 0
    we_days = 0

    for d_iso, row in daily_by_date.items():
        d_obj = dt.date.fromisoformat(d_iso)
        is_we = d_obj.weekday() >= 5
        if is_we:
            we_days += 1
        else:
            wd_days += 1
        if (s := _as_float(row.get("steps"))) is not None:
            (we_steps if is_we else wd_steps).append(s)
        if (sl := _as_float(row.get("sleep_seconds"))) is not None and sl > 0:
            (we_sleep if is_we else wd_sleep).append(sl / 3600.0)
        if (st := _as_float(row.get("stress_avg"))) is not None:
            (we_stress if is_we else wd_stress).append(st)
        bed_axis = _local_bedtime_axis_min(row.get("sleep_start_ts"))
        if bed_axis is not None:
            (we_bed if is_we else wd_bed).append(bed_axis)

    wd_workouts = sum(1 for d in training_dates if d.weekday() < 5)
    we_workouts = sum(1 for d in training_dates if d.weekday() >= 5)

    bedtime_shift_min: int | None = None
    if wd_bed and we_bed:
        bedtime_shift_min = int(round(statistics.median(we_bed) - statistics.median(wd_bed)))

    wd_steps_avg = int(round(_safe_mean(wd_steps))) if wd_steps else None
    we_steps_avg = int(round(_safe_mean(we_steps))) if we_steps else None
    wd_sleep_avg = round(_safe_mean(wd_sleep), 2) if wd_sleep else None
    we_sleep_avg = round(_safe_mean(we_sleep), 2) if we_sleep else None
    wd_stress_avg = int(round(_safe_mean(wd_stress))) if wd_stress else None
    we_stress_avg = int(round(_safe_mean(we_stress))) if we_stress else None

    wd_rate_pct = int(round((wd_workouts / wd_days) * 100.0)) if wd_days > 0 else 0
    we_rate_pct = int(round((we_workouts / we_days) * 100.0)) if we_days > 0 else 0
    total_w = wd_workouts + we_workouts
    wd_share_pct = int(round((wd_workouts / total_w) * 100.0)) if total_w > 0 else 0
    we_share_pct = (100 - wd_share_pct) if total_w > 0 else 0

    summary_parts: list[str] = []
    if wd_sleep_avg is not None and we_sleep_avg is not None:
        sl_diff_min = int(round((we_sleep_avg - wd_sleep_avg) * 60))
        if abs(sl_diff_min) >= 15:
            summary_parts.append(
                f"You sleep {abs(sl_diff_min)}m {'more' if sl_diff_min > 0 else 'less'} on weekends"
            )
    if wd_steps_avg is not None and we_steps_avg is not None and abs(we_steps_avg - wd_steps_avg) >= 800:
        summary_parts.append(
            f"{'more' if we_steps_avg > wd_steps_avg else 'fewer'} steps ({we_steps_avg:,} vs {wd_steps_avg:,})"
        )
    if bedtime_shift_min is not None and abs(bedtime_shift_min) >= 20:
        summary_parts.append(
            f"bedtime shifts {abs(bedtime_shift_min)}m {'later' if bedtime_shift_min > 0 else 'earlier'} on weekends"
        )
    if total_w >= 5 and abs(wd_rate_pct - we_rate_pct) >= 12:
        if wd_rate_pct > we_rate_pct:
            summary_parts.append(
                f"most workouts happen on weekdays ({wd_rate_pct}% of weekdays vs {we_rate_pct}% of weekend days)"
            )
        else:
            summary_parts.append(
                f"workouts cluster on weekends ({we_rate_pct}% of weekend days vs {wd_rate_pct}% of weekdays)"
            )
    we_summary = (
        "; ".join(summary_parts).capitalize() + "."
        if summary_parts
        else "Weekday and weekend rhythms are fairly balanced."
    )

    weekday_vs_weekend = {
        "weekday": {
            "days": wd_days,
            "steps_avg": wd_steps_avg,
            "sleep_hours_avg": wd_sleep_avg,
            "stress_avg": wd_stress_avg,
            "workouts_per_week": round((wd_workouts / wd_days) * 5.0, 2) if wd_days > 0 else 0.0,
            "workout_day_pct": wd_rate_pct,
            "workout_share_pct": wd_share_pct,
        },
        "weekend": {
            "days": we_days,
            "steps_avg": we_steps_avg,
            "sleep_hours_avg": we_sleep_avg,
            "stress_avg": we_stress_avg,
            "workouts_per_week": round((we_workouts / we_days) * 2.0, 2) if we_days > 0 else 0.0,
            "workout_day_pct": we_rate_pct,
            "workout_share_pct": we_share_pct,
        },
        "bedtime_shift_min": bedtime_shift_min,
        "summary": we_summary,
    }

    # Post-hard-workout next-day impact (gated to >= 5 hard days & >= 5 baseline days).
    pos_loads = sorted(v for v in daily_load.values() if v > 0)
    hard_threshold = 50.0
    if len(pos_loads) >= 8:
        q75 = pos_loads[int(len(pos_loads) * 0.75)]
        hard_threshold = min(50.0, q75) if q75 > 0 else 50.0

    hard_next: dict[str, list[float]] = {"hrv": [], "rhr": [], "sleep_h": [], "bb": []}
    base_next: dict[str, list[float]] = {"hrv": [], "rhr": [], "sleep_h": [], "bb": []}
    hard_days_count = 0
    base_days_count = 0

    for d_iso in sorted(daily_by_date.keys()):
        nxt = next_date_iso(d_iso)
        if not nxt or nxt not in daily_by_date:
            continue
        nxt_row = daily_by_date[nxt]
        is_hard = daily_load.get(d_iso, 0.0) >= hard_threshold
        bucket = hard_next if is_hard else base_next
        if is_hard:
            hard_days_count += 1
        else:
            base_days_count += 1
        if (hrv := _as_float(nxt_row.get("hrv_last_night"))) is not None:
            bucket["hrv"].append(hrv)
        if (rhr := _as_float(nxt_row.get("resting_hr"))) is not None:
            bucket["rhr"].append(rhr)
        if (sl := _as_float(nxt_row.get("sleep_seconds"))) is not None and sl > 0:
            bucket["sleep_h"].append(sl / 3600.0)
        if (bb := _as_float(nxt_row.get("body_battery_high"))) is not None:
            bucket["bb"].append(bb)

    post_hard_workout: dict[str, Any] | None = None
    if hard_days_count >= 5 and base_days_count >= 5:
        hrv_d = (
            round(_safe_mean(hard_next["hrv"]) - _safe_mean(base_next["hrv"]), 1)
            if hard_next["hrv"] and base_next["hrv"]
            else None
        )
        rhr_d = (
            round(_safe_mean(hard_next["rhr"]) - _safe_mean(base_next["rhr"]), 1)
            if hard_next["rhr"] and base_next["rhr"]
            else None
        )
        sl_d = (
            int(round((_safe_mean(hard_next["sleep_h"]) - _safe_mean(base_next["sleep_h"])) * 60))
            if hard_next["sleep_h"] and base_next["sleep_h"]
            else None
        )
        bb_d = (
            int(round(_safe_mean(hard_next["bb"]) - _safe_mean(base_next["bb"])))
            if hard_next["bb"] and base_next["bb"]
            else None
        )
        ph_parts: list[str] = []
        if hrv_d is not None and abs(hrv_d) >= 1.5:
            ph_parts.append(f"HRV {hrv_d:+.1f} ms")
        if rhr_d is not None and abs(rhr_d) >= 0.8:
            ph_parts.append(f"RHR {rhr_d:+.1f} bpm")
        if sl_d is not None and abs(sl_d) >= 10:
            ph_parts.append(f"sleep {sl_d:+d}m")
        if bb_d is not None and abs(bb_d) >= 3:
            ph_parts.append(f"Body Battery {bb_d:+d}")
        post_hard_workout = {
            "hard_days": hard_days_count,
            "baseline_days": base_days_count,
            "hard_threshold_load": round(hard_threshold, 1),
            "hrv_delta": hrv_d,
            "rhr_delta": rhr_d,
            "sleep_delta_min": sl_d,
            "bb_delta": bb_d,
            "summary": (
                f"After hard sessions (load ≥ {int(round(hard_threshold))}), next day shows: "
                + ", ".join(ph_parts) + "."
                if ph_parts
                else "Next-day recovery stays steady after hard sessions."
            ),
        }

    # Consistency rankings across tracked habits.
    habits: list[dict[str, Any]] = []
    if "steps" not in unavail:
        goal_days = [
            row
            for row in daily_by_date.values()
            if (_as_float(row.get("step_goal")) or 0.0) > 0 and row.get("steps") is not None
        ]
        if goal_days:
            hit = sum(1 for r in goal_days if float(r["steps"]) >= float(r["step_goal"]))
            habits.append(
                {
                    "key": "step_goal_hit_pct",
                    "label": "Step goal hit",
                    "pct": int(round(hit * 100.0 / len(goal_days))),
                    "hits": hit,
                    "total": len(goal_days),
                    "unit": "days",
                }
            )
    if "sleep" not in unavail:
        sl_days = [float(r["sleep_seconds"]) / 3600.0 for r in daily_by_date.values() if (_as_float(r.get("sleep_seconds")) or 0) > 0]
        if sl_days:
            hit_7h = sum(1 for h in sl_days if h >= 7.0)
            habits.append(
                {
                    "key": "sleep_7h_pct",
                    "label": "Sleep ≥ 7h",
                    "pct": int(round(hit_7h * 100.0 / len(sl_days))),
                    "hits": hit_7h,
                    "total": len(sl_days),
                    "unit": "days",
                }
            )
    if daily_by_date:
        all_weeks = {
            (dt.date.fromisoformat(d).isocalendar().year, dt.date.fromisoformat(d).isocalendar().week)
            for d in daily_by_date
        }
        trained_weeks = {(d.isocalendar().year, d.isocalendar().week) for d in training_dates}
        if all_weeks:
            hit_wk = len(all_weeks & trained_weeks)
            habits.append(
                {
                    "key": "weekly_training_pct",
                    "label": "Active training weeks",
                    "pct": int(round(hit_wk * 100.0 / len(all_weeks))),
                    "hits": hit_wk,
                    "total": len(all_weeks),
                    "unit": "weeks",
                }
            )

    habits_sorted = sorted(habits, key=lambda h: h["pct"], reverse=True)
    consistency = {
        "habits": habits_sorted,
        "strongest": habits_sorted[0] if habits_sorted else None,
        "most_variable": habits_sorted[-1] if len(habits_sorted) >= 2 else None,
    }

    return {
        "weekday_vs_weekend": weekday_vs_weekend,
        "post_hard_workout": post_hard_workout,
        "consistency": consistency,
    }


def _compute_sports(enriched_activities: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    training = [a for a in enriched_activities if is_training_activity(a)]
    hrr_by_sport = compute_sport_hrr_summary(training)
    prs = compute_activity_prs(training)
    prs_by_sport = prs.get("by_sport") if isinstance(prs.get("by_sport"), Mapping) else {}

    monthly_mix: list[dict[str, Any]] = []
    month_buckets: dict[int, list[Mapping[str, Any]]] = {m: [] for m in range(1, 13)}
    for act in training:
        d_iso = str(act.get("date_iso") or "")
        m = _month_of(d_iso)
        if m is not None:
            month_buckets[m].append(act)

    for m in range(1, 13):
        acts = month_buckets[m]
        easy_min = 0.0
        hard_min = 0.0
        sport_counts: dict[str, int] = {}
        for act in acts:
            sp = _normalize_pr_sport(act.get("activity_type")) or "other"
            sport_counts[sp] = sport_counts.get(sp, 0) + 1
            dur_min = (float(act.get("moving_duration_s") or act.get("duration_s") or 0.0)) / 60.0
            easy_pct, hard_pct = _easy_hard_from_zones(act.get("hr_zones"))
            if easy_pct is not None and hard_pct is not None and (easy_pct + hard_pct) > 0:
                total = easy_pct + hard_pct
                easy_min += dur_min * (easy_pct / total)
                hard_min += dur_min * (hard_pct / total)
        top_sport = _format_sport_label(max(sport_counts.items(), key=lambda kv: kv[1])[0]) if sport_counts else None
        monthly_mix.append(
            {
                "month": m,
                "label": MONTH_LABELS[m - 1],
                "easy_min": int(round(easy_min)),
                "hard_min": int(round(hard_min)),
                "sessions": len(acts),
                "top_sport": top_sport,
            }
        )

    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for act in training:
        sp = _normalize_pr_sport(act.get("activity_type")) or "other"
        grouped.setdefault(sp, []).append(act)

    by_sport: list[dict[str, Any]] = []
    for sp, acts in grouped.items():
        total_s = sum(float(a.get("duration_s") or 0.0) for a in acts)
        total_m = sum(float(a.get("distance_m") or 0.0) for a in acts)
        total_elev = sum(float(a.get("elevation_gain_m") or 0.0) for a in acts)
        raw_pr = prs_by_sport.get(sp)
        year_best: list[dict[str, Any]] = []
        if isinstance(raw_pr, Mapping):
            metrics = raw_pr.get("metrics") if isinstance(raw_pr.get("metrics"), Sequence) else ()
            for item in metrics:
                if not isinstance(item, Mapping):
                    continue
                year_best.append(
                    {
                        "label": str(item.get("label") or ""),
                        "value": str(item.get("value") or ""),
                        "date_iso": str(item.get("date_iso") or ""),
                    }
                )
        by_sport.append(
            {
                "sport": sp,
                "label": _format_sport_label(sp),
                "sessions": len(acts),
                "hours": round(total_s / 3600.0, 1),
                "distance_km": round(total_m / 1000.0, 1) if total_m > 0 else 0.0,
                "elevation_m": int(round(total_elev)) if total_elev > 0 else 0,
                "hrr_summary": hrr_by_sport.get(sp),
                "year_best": year_best,
            }
        )
    by_sport.sort(key=lambda item: (-item["sessions"], -item["hours"], item["sport"]))
    return {"monthly_mix": monthly_mix, "by_sport": by_sport}


def compute_year_review_stats(
    conn: sqlite3.Connection,
    year: int,
    *,
    today: dt.date | None = None,
    hrr_loader: HrrLoader | None = None,
) -> dict[str, Any]:
    """Compute full deterministic Year in Review stats from local SQLite for a calendar year."""
    target_today = today or user_today(conn)
    start_iso = f"{year:04d}-01-01"
    end_iso = f"{year:04d}-12-31"
    year_start = dt.date(year, 1, 1)
    year_end = dt.date(year, 12, 31)
    elapsed_end = min(target_today, year_end)
    calendar_days_total = 366 if calendar.isleap(year) else 365
    calendar_days_elapsed = max(1, (elapsed_end - year_start).days + 1)

    daily_rows = conn.execute(
        f"""
        SELECT {", ".join(DAILY_SERIES_FIELDS)}
        FROM daily_metrics
        WHERE date_iso BETWEEN ? AND ?
        ORDER BY date_iso ASC
        """,
        (start_iso, end_iso),
    ).fetchall()
    vo2_rows = conn.execute(
        """
        SELECT date_iso, vo2_max_running, vo2_max_cycling, vo2_max_generic,
               fitness_age, achievable_fitness_age
        FROM vo2_max_records
        WHERE date_iso BETWEEN ? AND ?
        ORDER BY date_iso ASC
        """,
        (start_iso, end_iso),
    ).fetchall()
    act_rows = conn.execute(
        f"""
        SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, start_time_utc, raw_json
        FROM activities
        WHERE date_iso BETWEEN ? AND ?
        ORDER BY COALESCE(start_time_utc, start_time_local, date_iso) ASC
        """,
        (start_iso, end_iso),
    ).fetchall()

    hr_bounds = load_hr_zone_bounds(conn)
    daily_dicts = [dict(r) for r in daily_rows]
    vo2_dicts = [dict(r) for r in vo2_rows]

    cardio_rows = [
        r
        for r in act_rows
        if is_training_activity(dict(r))
        and _normalize_pr_sport(r["activity_type"]) != "strength_training"
    ]
    loader = hrr_loader or _default_hrr_loader
    hrr_map = loader(conn, cardio_rows)

    enriched_activities = [
        enrich_activity(
            dict(r),
            hr_zone_bounds=hr_bounds,
            hrr=hrr_map.get(str(r["activity_id"])),
        )
        for r in act_rows
    ]
    training_acts = [a for a in enriched_activities if is_training_activity(a)]

    daily_by_date: dict[str, Mapping[str, Any]] = {
        str(r["date_iso"]): r for r in daily_dicts if r.get("date_iso")
    }
    daily_load: dict[str, float] = {}
    training_dates: list[dt.date] = []
    for act in training_acts:
        d_iso = str(act.get("date_iso") or "")[:10]
        if len(d_iso) != 10:
            continue
        try:
            training_dates.append(dt.date.fromisoformat(d_iso))
        except ValueError:
            continue
        load_val = compute_activity_load(act)[0] or 0.0
        daily_load[d_iso] = daily_load.get(d_iso, 0.0) + max(0.0, load_val)

    # Monthly trajectory aggregation.
    monthly: list[dict[str, Any]] = []
    m_daily: dict[int, list[Mapping[str, Any]]] = {m: [] for m in range(1, 13)}
    m_vo2: dict[int, list[float]] = {m: [] for m in range(1, 13)}
    m_acts: dict[int, list[Mapping[str, Any]]] = {m: [] for m in range(1, 13)}

    for r in daily_dicts:
        m = _month_of(str(r.get("date_iso") or ""))
        if m is not None:
            m_daily[m].append(r)
    for r in vo2_dicts:
        m = _month_of(str(r.get("date_iso") or ""))
        v = _extract_vo2(r)
        if m is not None and v is not None:
            m_vo2[m].append(v)
    for act in training_acts:
        m = _month_of(str(act.get("date_iso") or ""))
        if m is not None:
            m_acts[m].append(act)

    for m in range(1, 13):
        rows_m = m_daily[m]
        acts_m = m_acts[m]
        rhr_vals = [float(r["resting_hr"]) for r in rows_m if r.get("resting_hr") is not None]
        hrv_vals = [float(r["hrv_last_night"]) for r in rows_m if r.get("hrv_last_night") is not None]
        sl_vals = [float(r["sleep_seconds"]) / 3600.0 for r in rows_m if (_as_float(r.get("sleep_seconds")) or 0) > 0]
        wt_vals = [float(r["weight_kg"]) for r in rows_m if (_as_float(r.get("weight_kg")) or 0) > 0]
        st_vals = [float(r["steps"]) for r in rows_m if r.get("steps") is not None]
        str_vals = [float(r["stress_avg"]) for r in rows_m if r.get("stress_avg") is not None]
        bb_vals = [float(r["body_battery_high"]) for r in rows_m if r.get("body_battery_high") is not None]
        hrr_vals = [
            float(a["hrr"]["hrr_2m_bpm"])
            for a in acts_m
            if isinstance(a.get("hrr"), Mapping)
            and not a["hrr"].get("cooldown_detected")
            and a["hrr"].get("hrr_2m_bpm") is not None
            and _normalize_pr_sport(a.get("activity_type")) != "strength_training"
        ]
        load_tot = sum(max(0.0, compute_activity_load(a)[0] or 0.0) for a in acts_m)
        rhr_med = _safe_median(rhr_vals)
        hrv_med = _safe_median(hrv_vals)
        sl_avg = _safe_mean(sl_vals)
        wt_avg = _safe_mean(wt_vals)
        st_avg = _safe_mean(st_vals)
        str_avg = _safe_mean(str_vals)
        bb_avg = _safe_mean(bb_vals)
        hrr_med = _safe_median(hrr_vals)
        monthly.append(
            {
                "month": m,
                "label": MONTH_LABELS[m - 1],
                "days": len(rows_m),
                "rhr_median": int(round(rhr_med)) if rhr_med is not None else None,
                "hrv_median": int(round(hrv_med)) if hrv_med is not None else None,
                "sleep_hours_avg": round(sl_avg, 2) if sl_avg is not None else None,
                "weight_kg_avg": round(wt_avg, 1) if wt_avg is not None else None,
                "vo2_max_latest": round(m_vo2[m][-1], 1) if m_vo2[m] else None,
                "hrr_2m_median": int(round(hrr_med)) if hrr_med is not None else None,
                "steps_avg": int(round(st_avg)) if st_avg is not None else None,
                "stress_avg": int(round(str_avg)) if str_avg is not None else None,
                "bb_high_avg": int(round(bb_avg)) if bb_avg is not None else None,
                "training_load_total": round(load_tot, 1) if acts_m else 0.0,
                "workout_count": len(acts_m),
            }
        )

    # 365/366-day heatmap array.
    q1, q2, q3 = _compute_load_levels(daily_load)
    heatmap: list[dict[str, Any]] = []
    cur = year_start
    while cur <= year_end:
        d_iso = cur.isoformat()
        row = daily_by_date.get(d_iso)
        ld = daily_load.get(d_iso)
        sl_s = _as_float(row.get("sleep_seconds")) if row else None
        sl_h = round(sl_s / 3600.0, 2) if (sl_s is not None and sl_s > 0) else None
        bb_raw = row.get("body_battery_high") if row else None
        bb_int = int(round(float(bb_raw))) if (bb_raw is not None and not isinstance(bb_raw, bool)) else None
        heatmap.append(
            {
                "d": d_iso,
                "w": cur.weekday(),
                "m": cur.month,
                "load_lvl": _level_from_load(ld, q1, q2, q3),
                "sleep_lvl": _level_from_sleep(sl_h),
                "bb_lvl": _level_from_bb(bb_int),
                "load": round(ld, 1) if ld is not None else None,
                "sleep_h": sl_h,
                "bb": bb_int,
            }
        )
        cur += dt.timedelta(days=1)

    dates_sorted = sorted(daily_by_date.keys())
    coverage_today = dt.date.fromisoformat(dates_sorted[-1]) if dates_sorted else elapsed_end
    unavailable_domains = _year_unavailable_domains(
        daily_dicts, vo2_dicts, enriched_activities, coverage_today=coverage_today
    )
    days_with_data = len(daily_by_date)
    is_partial = days_with_data < 180
    is_ytd = year == target_today.year and target_today < year_end
    raw_pct = (days_with_data / calendar_days_elapsed) * 100.0 if calendar_days_elapsed > 0 else 0.0
    coverage_pct = 100.0 if days_with_data >= calendar_days_elapsed else min(99.9, round(raw_pct, 1))
    coverage = {
        "year": year,
        "days_with_data": days_with_data,
        "calendar_days_elapsed": calendar_days_elapsed,
        "calendar_days_total": calendar_days_total,
        "coverage_pct": coverage_pct,
        "first_date": dates_sorted[0] if dates_sorted else None,
        "last_date": dates_sorted[-1] if dates_sorted else None,
        "active_months": sum(1 for m in monthly if m["days"] > 0),
        "activity_count": len(enriched_activities),
        "training_count": len(training_acts),
        "is_partial": is_partial,
        "is_ytd": is_ytd,
        "backfill_hint_days": 365 if is_partial else 0,
        "unavailable_domains": unavailable_domains,
    }

    return {
        "meta": {"stats_version": YEAR_REVIEW_STATS_VERSION},
        "coverage": coverage,
        "trajectory": {
            "monthly": monthly,
            "shifts": _compute_shifts(monthly),
        },
        "heatmap": heatmap,
        "seasons": _compute_seasons(monthly, training_dates, daily_by_date),
        "patterns": _compute_patterns(daily_by_date, daily_load, training_dates, unavailable_domains),
        "sports": _compute_sports(enriched_activities),
    }


def build_year_review_llm_context(stats: Mapping[str, Any]) -> dict[str, Any]:
    """Build a compact (~1.5-2.5 KB), strictly PII-free digest for LLM narrative generation."""
    traj = stats.get("trajectory") if isinstance(stats.get("trajectory"), Mapping) else {}
    raw_monthly = traj.get("monthly") if isinstance(traj.get("monthly"), Sequence) else ()
    compact_monthly = [
        {k: v for k, v in m.items() if v is not None and (k != "training_load_total" or v > 0)}
        for m in raw_monthly
        if isinstance(m, Mapping) and int(m.get("days") or 0) > 0
    ]

    sports = stats.get("sports") if isinstance(stats.get("sports"), Mapping) else {}
    monthly_mix = sports.get("monthly_mix") if isinstance(sports.get("monthly_mix"), Sequence) else ()
    easy_total = sum(int(m.get("easy_min") or 0) for m in monthly_mix if isinstance(m, Mapping))
    hard_total = sum(int(m.get("hard_min") or 0) for m in monthly_mix if isinstance(m, Mapping))
    mix_total = easy_total + hard_total

    by_sport_raw = sports.get("by_sport") if isinstance(sports.get("by_sport"), Sequence) else ()
    compact_sports = []
    for sp in by_sport_raw:
        if not isinstance(sp, Mapping):
            continue
        item: dict[str, Any] = {
            "sport": sp.get("sport"),
            "sessions": sp.get("sessions"),
            "hours": sp.get("hours"),
        }
        if (sp.get("distance_km") or 0) > 0:
            item["distance_km"] = sp.get("distance_km")
        if (sp.get("elevation_m") or 0) > 0:
            item["elevation_m"] = sp.get("elevation_m")
        hrr = sp.get("hrr_summary")
        if isinstance(hrr, Mapping) and hrr.get("count", 0) >= 3:
            item["hrr_trend"] = {
                "recent_2m_bpm": hrr.get("recent_median_2m_bpm"),
                "delta_bpm": hrr.get("delta_bpm"),
                "trend": hrr.get("trend"),
            }
        compact_sports.append(item)

    return {
        "coverage": stats.get("coverage") or {},
        "shifts": traj.get("shifts") or [],
        "monthly": compact_monthly,
        "seasons": stats.get("seasons") or {},
        "patterns": stats.get("patterns") or {},
        "sports": {
            "easy_pct": round(easy_total * 100.0 / mix_total, 1) if mix_total > 0 else None,
            "hard_pct": round(hard_total * 100.0 / mix_total, 1) if mix_total > 0 else None,
            "by_sport": compact_sports,
        },
    }


def build_year_review_prompts(
    context: Mapping[str, Any],
    *,
    language: str = "en",
) -> tuple[str, str]:
    lang_label = (language or "en").strip() or "en"
    system_prompt = (
        "You are a thoughtful personal health and training analyst writing a personalized Year in Review story. "
        "Base EVERY insight strictly on the provided JSON aggregates — never invent numbers, workouts, or events. "
        "PARTIAL-YEAR HONESTY: If coverage.is_partial is true, explicitly acknowledge the actual days covered "
        "(e.g., 'based on 92 days tracked') in overview and avoid calling it a full 365-day year. "
        "DOMAIN HONESTY: Never criticize or advise tracking metrics listed in coverage.unavailable_domains. "
        "CORRELATION VS CAUSATION: Treat observational patterns (like post_hard_workout) strictly as correlations — "
        "say 'were followed by 19m less sleep', NEVER 'cost you 19 minutes of sleep' or 'caused'. "
        "ANCHOR CLAIMS: Pair subjective labels (e.g. 'well polarized', 'recovery improved') with their baseline or rule "
        "(e.g. '81% easy vs 80/20 target', 'HR Recovery +3 bpm vs winter'). "
        "EXACT NUMERIC FIDELITY: Cite ONLY the exact canonical numbers from coverage, shifts, seasons, patterns, and sports "
        "(never estimate, round differently, or alter active weeks, sleep deltas, or Body Battery values). "
        "Focus on meaningful trends, shifts over time, recovery vs training patterns, and actionable next-year focus — "
        "NOT a boring list of raw totals. "
        f"Write all user-facing strings in language '{lang_label}'. "
        "Return ONLY valid JSON with this exact schema:\n"
        '{"headline": "max 75 chars, memorable summary of the year", '
        '"archetype": "2-4 words (e.g. Steady Rebuilder)", '
        '"overview": "2-3 concise sentences summarizing trajectory and state", '
        '"chapters": [{"title": "short <= 40 chars", "period": "e.g. Jan-Apr or Oct-Dec", "insight": "1-2 sentences backed by actual shifts"}], '
        '"what_worked": ["2-3 concrete bullets"], '
        '"blind_spot": ["2-3 concise bullets on the biggest patterns or risks"], '
        '"next_year_focus": ["2-3 concrete, realistic priorities"]}'
    )
    user_prompt = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    return system_prompt, user_prompt


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from LLM.")
    return parsed


def _clean_str_list(raw: Any, *, max_items: int = 3) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        s = str(item or "").strip()
        if s:
            out.append(s)
        if len(out) >= max_items:
            break
    return out


def parse_year_review_json(raw_text: str) -> dict[str, Any]:
    data = _extract_json_object(raw_text)
    headline = str(data.get("headline") or "").strip()[:75]
    archetype = str(data.get("archetype") or "").strip()[:48]
    overview = str(data.get("overview") or "").strip()
    if not headline or not overview:
        raise ValueError("Year review JSON missing required 'headline' or 'overview'.")

    chapters: list[dict[str, str]] = []
    raw_chapters = data.get("chapters")
    if isinstance(raw_chapters, list):
        for ch in raw_chapters[:4]:
            if not isinstance(ch, Mapping):
                continue
            title = str(ch.get("title") or "").strip()[:48]
            period = str(ch.get("period") or "").strip()[:32]
            insight = str(ch.get("insight") or "").strip()
            if title and insight:
                chapters.append({"title": title, "period": period, "insight": insight})

    raw_blind_spot = data.get("blind_spot")
    if isinstance(raw_blind_spot, list):
        blind_spot = _clean_str_list(raw_blind_spot, max_items=3)
    else:
        single_bs = str(raw_blind_spot or "").strip()
        blind_spot = [single_bs] if single_bs else []

    return {
        "headline": headline,
        "archetype": archetype or "Year in Motion",
        "overview": overview,
        "chapters": chapters,
        "what_worked": _clean_str_list(data.get("what_worked"), max_items=3),
        "blind_spot": blind_spot,
        "next_year_focus": _clean_str_list(data.get("next_year_focus"), max_items=3),
    }


def run_year_review_ai(
    conn: sqlite3.Connection,
    settings: Settings,
    year: int,
    *,
    stats: Mapping[str, Any] | None = None,
    today: dt.date | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Generate and persist the AI Year in Review narrative into year_reviews and llm_runs."""
    provider = settings.llm_provider.strip().lower()
    model = settings.llm_model.strip()
    if provider == "none" or not model:
        raise RuntimeError("LLM is not configured — set LLM_PROVIDER and LLM_MODEL in .env")

    computed_stats = dict(stats) if stats is not None else compute_year_review_stats(conn, year, today=today)
    cov = computed_stats.get("coverage") if isinstance(computed_stats.get("coverage"), Mapping) else {}
    cov_days = int(cov.get("days_with_data") or 0)
    act_count = int(cov.get("activity_count") or 0)
    now_iso = _utc_now_iso()

    upsert_year_review_stats(
        conn,
        year=year,
        coverage_days=cov_days,
        activity_count=act_count,
        computed_at=now_iso,
        stats=computed_stats,
    )
    conn.commit()

    context = build_year_review_llm_context(computed_stats)
    sys_prompt, usr_prompt = build_year_review_prompts(context, language=settings.llm_language)

    client: httpx.Client | None = None
    if transport is not None:
        client = httpx.Client(transport=transport, timeout=60.0)
    try:
        result = call_llm(
            provider=provider,
            model=model,
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            response_parser=parse_year_review_json,
            client=client,
        )
    finally:
        if client is not None:
            client.close()

    insert_llm_run(
        conn,
        created_at=now_iso,
        window_days=365,
        provider=result.provider,
        model=result.model,
        prompt_hash=result.prompt_hash,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cost_usd=result.cost_usd,
        latency_ms=result.latency_ms,
        summary_json=(
            json.dumps({"year_review": {"year": year, **result.summary}}, ensure_ascii=False, separators=(",", ":"))
            if result.status == "ok" and result.summary is not None
            else None
        ),
        status=result.status,
        error_text=result.error_text,
    )
    if result.status != "ok" or result.summary is None:
        conn.commit()
        raise RuntimeError(result.error_text or "LLM returned an empty year review.")

    upsert_year_review_ai(
        conn,
        year=year,
        ai_review=result.summary,
        ai_generated_at=now_iso,
        provider=result.provider,
        model=result.model,
        language=settings.llm_language,
        coverage_days=cov_days,
        cost_usd=result.cost_usd,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
    )
    conn.commit()
    return {
        "year": year,
        "ai_review": result.summary,
        "ai_meta": {
            "generated_at": now_iso,
            "provider": result.provider,
            "model": result.model,
            "language": settings.llm_language,
            "coverage_days": cov_days,
            "cost_usd": result.cost_usd,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "latency_ms": result.latency_ms,
        },
    }
