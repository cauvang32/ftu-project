"""Data-driven working-day, holiday, and compensatory workday deadline engine."""

import datetime as dt
from typing import Any, Optional

from fastapi import HTTPException

from .config import REFERENCE_DATE
from .db import fetch_dicts


def normalize_policy(row: dict) -> dict:
    return {
        "policy_code": row["policy_code"],
        "unit_id": int(row["unit_id"]),
        "duration_days": int(row["duration_days"]),
        "counting_mode": row["counting_mode"],
        "exclude_weekends": bool(row["exclude_weekends"]),
        "exclude_public_holidays": bool(row["exclude_public_holidays"]),
        "exclude_university_breaks": bool(row["exclude_university_breaks"]),
        "include_start_date": bool(row["include_start_date"]),
        "policy_summary": row["policy_summary"],
        "legal_basis": row.get("legal_basis"),
    }


def normalize_holiday(row: dict) -> dict:
    hdate = row["holiday_date"]
    if isinstance(hdate, dt.date):
        hdate = hdate.isoformat()
    return {
        "holiday_date": str(hdate),
        "holiday_name": row["holiday_name"],
        "calendar_type": row["calendar_type"],
        "is_working_day": bool(row["is_working_day"]),
        "note": row.get("note"),
    }


def compute_deadline_breakdown(start_date: Any, policy: dict, holidays: list[dict]) -> dict:
    start_dt = dt.date.fromisoformat(str(start_date)) if not isinstance(start_date, dt.date) else start_date
    pol = normalize_policy(policy)
    hol_map = {h["holiday_date"]: normalize_holiday(h) for h in holidays}

    duration = pol["duration_days"]
    counting_mode = pol["counting_mode"]
    d = start_dt if pol["include_start_date"] else (start_dt + dt.timedelta(days=1))
    counted = 0
    step = 0
    skipped_dates: list[dict] = []
    compensatory_workdays: list[dict] = []

    while counted < duration and step < 120:
        step += 1
        d_iso = d.isoformat()
        wd = d.weekday()
        hol = hol_map.get(d_iso)
        counts = True
        skip_type = None
        skip_reason = None

        if counting_mode == "working_days":
            if hol and hol["calendar_type"] == "compensatory_workday" and hol["is_working_day"]:
                counts = True
                if wd >= 5:
                    compensatory_workdays.append({"date": d_iso, "reason": hol["holiday_name"]})
            elif hol and hol["calendar_type"] == "public_holiday" and pol["exclude_public_holidays"]:
                counts = False
                skip_type = "public_holiday"
                skip_reason = hol["holiday_name"]
            elif hol and hol["calendar_type"] == "university_break" and pol["exclude_university_breaks"]:
                counts = False
                skip_type = "university_break"
                skip_reason = hol["holiday_name"]
            elif wd >= 5 and pol["exclude_weekends"]:
                counts = False
                skip_type = "weekend"
                skip_reason = "Cuối tuần (Thứ 7)" if wd == 5 else "Cuối tuần (Chủ nhật)"

        if counts:
            counted += 1
            if counted >= duration:
                break
        else:
            skipped_dates.append({"date": d_iso, "type": skip_type, "reason": skip_reason})
        d += dt.timedelta(days=1)

    return {
        "deadline_date": d.isoformat(),
        "skipped_dates": skipped_dates,
        "compensatory_workdays": compensatory_workdays,
        "counted_working_days": counted,
        "total_calendar_span": (d - start_dt).days,
    }


def load_policies_and_holidays(cur) -> tuple[list[dict], list[dict]]:
    cur.execute(
        """SELECT policy_code, unit_id, duration_days, counting_mode,
                  exclude_weekends, exclude_public_holidays, exclude_university_breaks,
                  include_start_date, policy_summary, legal_basis
           FROM core_deadline_policy
           ORDER BY CASE policy_code
               WHEN 'grade_appeal' THEN 1
               WHEN 'diploma_verify' THEN 2
               WHEN 'legal_review' THEN 3
               WHEN 'complaint' THEN 4
               ELSE 9
           END, policy_code"""
    )
    policies = [normalize_policy(r) for r in fetch_dicts(cur)]
    cur.execute(
        """SELECT holiday_date, holiday_name, calendar_type, is_working_day, note
           FROM core_holiday
           ORDER BY holiday_date"""
    )
    holidays = [normalize_holiday(r) for r in fetch_dicts(cur)]
    return policies, holidays


def parse_as_of(as_of: Optional[str]) -> dt.date:
    if not as_of:
        return REFERENCE_DATE
    raw = as_of.strip()
    if len(raw) != 10:
        raise HTTPException(status_code=400, detail="Tham số as_of phải đúng định dạng YYYY-MM-DD.")
    try:
        return dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Tham số as_of phải đúng định dạng YYYY-MM-DD.") from exc


def enrich_score_deadlines(scores: list[dict], grade_policy: dict, holidays: list[dict], as_of_dt: dt.date) -> list[dict]:
    for s in scores:
        pub = dt.date.fromisoformat(s["published_at"])
        bd = compute_deadline_breakdown(pub, grade_policy, holidays)
        dl_dt = dt.date.fromisoformat(bd["deadline_date"])
        is_before = as_of_dt < pub
        is_expired = as_of_dt > dl_dt
        s["deadline"] = bd["deadline_date"]
        s["deadline_date"] = bd["deadline_date"]
        s["skipped_dates"] = bd["skipped_dates"]
        s["compensatory_workdays"] = bd["compensatory_workdays"]
        s["counted_working_days"] = bd["counted_working_days"]
        s["total_calendar_span"] = bd["total_calendar_span"]
        s["is_expired"] = is_expired
        s["is_before_publish"] = is_before
        s["eligible"] = (not is_before) and (not is_expired)
        s["deadline_status"] = "before_publish" if is_before else ("expired" if is_expired else "eligible")
        s["already_appealed"] = bool(s["already_appealed"])
    return scores


def add_working_days(start: dt.date, days: int) -> dt.date:
    cur = start
    added = 0
    while added < days:
        cur += dt.timedelta(days=1)
        if cur.weekday() < 5:
            added += 1
    return cur
