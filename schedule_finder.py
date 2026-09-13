"""
Schedule finder: match discovered course groups against the days and hours a student is free,
rank the courses that fit, and flag groups that clash with groups already queued for auto-choose.
Pure functions over rows from db.get_groups_with_schedule() and db.get_chooser_targets().
"""
import re

MODES = ("all", "any")
SORTS = ("best", "name", "earliest", "fewest_days", "capacity")
_HHMM_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")
_NO_TIME = 10 ** 6


def parse_hhmm(value) -> int:
    """'09:30' -> 570 (minutes from midnight)."""
    m = _HHMM_RE.match(str(value or ""))
    if not m:
        raise ValueError(f"Invalid time {value!r}; use HH:MM")
    hours, minutes = int(m.group(1)), int(m.group(2))
    if minutes > 59 or hours > 24 or (hours == 24 and minutes):
        raise ValueError(f"Invalid time {value!r}; use HH:MM")
    return hours * 60 + minutes


def parse_availability(raw) -> dict:
    """{"5": [["09:00", "14:00"]], "0": []} -> {5: [(540, 840)], 0: []}. An empty list means the whole day."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("availability must map a day index (0=Monday) to a list of [from, to] ranges")
    availability = {}
    for day, ranges in raw.items():
        try:
            day_index = int(day)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid day {day!r}; use 0 (Monday) to 6 (Sunday)")
        if not 0 <= day_index <= 6:
            raise ValueError(f"Invalid day {day!r}; use 0 (Monday) to 6 (Sunday)")
        if not isinstance(ranges or [], list):
            raise ValueError("Each day needs a list of [from, to] ranges")
        parsed = []
        for r in ranges or []:
            if not isinstance(r, (list, tuple)) or len(r) != 2:
                raise ValueError("Each time range must be [from, to]")
            start, end = parse_hhmm(r[0]), parse_hhmm(r[1])
            if end <= start:
                raise ValueError(f"Time range {r[0]}–{r[1]} must end after it starts")
            parsed.append((start, end))
        availability[day_index] = parsed
    return availability


def session_fits(session, availability) -> bool:
    day, start, end = session.get("day_index"), session.get("start_min"), session.get("end_min")
    if day is None or start is None or end is None or day not in availability:
        return False
    ranges = availability[day]
    return not ranges or any(lo <= start and end <= hi for lo, hi in ranges)


def sessions_overlap(a, b) -> bool:
    if None in (a.get("day_index"), a.get("start_min"), a.get("end_min"), b.get("start_min"), b.get("end_min")):
        return False
    return a["day_index"] == b.get("day_index") and a["start_min"] < b["end_min"] and b["start_min"] < a["end_min"]


def group_number_key(number):
    """Natural order for group numbers: 1.2 < 1.10 < 2.1."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"[.\s]+", str(number or "")) if part]


def _target_key(course_url, group_number):
    return (course_url or "", str(group_number or "").strip())


def find_courses(groups, availability=None, mode="all", query="", sort="best", targets=(), hide_conflicts=False) -> dict:
    """Courses with at least one group that fits `availability`, ranked by `sort`.

    mode "all": every session of a group must fit; "any": at least one session fits.
    No availability (no days chosen) means no schedule constraint. `query` matches course name, code
    or lecturer. Groups already queued in `targets` are marked; groups whose sessions overlap a queued
    group of another course list those clashes, and are dropped when hide_conflicts is set."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of: {', '.join(MODES)}")
    if sort not in SORTS:
        raise ValueError(f"sort must be one of: {', '.join(SORTS)}")
    availability = availability or {}
    needle = (query or "").strip().casefold()
    queued_keys = {_target_key(t.get("course_url"), t.get("group_number")) for t in targets}
    queued_groups = [g for g in groups if _target_key(g["course_url"], g["group_number"]) in queued_keys]

    courses = {}
    for g in groups:
        course = courses.setdefault(g["course_id"], {
            "course_id": g["course_id"],
            "course_url": g["course_url"],
            "course_name": g.get("course_name") or "",
            "course_code": g.get("course_code") or "",
            "semester_text": g.get("semester_text") or "",
            "total_groups": 0,
            "groups": [],
        })
        course["total_groups"] += 1
        haystack = " ".join((course["course_name"], course["course_code"], g.get("lecturer_name") or "")).casefold()
        if needle and needle not in haystack:
            continue
        sessions = g.get("sessions") or []
        if availability:
            marks = [session_fits(s, availability) for s in sessions]
            fits = bool(sessions) and (all(marks) if mode == "all" else any(marks))
        else:
            marks, fits = [True] * len(sessions), True
        if not fits:
            continue
        conflicts = sorted({
            f"{q.get('course_code') or q.get('course_name')} · group {q['group_number']}"
            for q in queued_groups
            if q["course_id"] != g["course_id"]
            and any(sessions_overlap(s, qs) for s in sessions for qs in q.get("sessions") or [])
        })
        if conflicts and hide_conflicts:
            continue
        timed = [s for s in sessions if s.get("start_min") is not None]
        course["groups"].append({
            "group_id": g["group_id"],
            "group_number": g["group_number"],
            "lecturer_name": g.get("lecturer_name") or "",
            "capacity": g.get("capacity"),
            "sessions": [dict(s, fits=m) for s, m in zip(sessions, marks)],
            "full_fit": bool(sessions) and all(marks),
            "days": sorted({s["day_index"] for s in sessions if s.get("day_index") is not None}),
            "earliest_start": min((s["start_min"] for s in timed), default=None),
            "latest_end": max((s["end_min"] for s in timed), default=None),
            "queued": _target_key(g["course_url"], g["group_number"]) in queued_keys,
            "conflicts": conflicts,
        })

    results = [c for c in courses.values() if c["groups"]]
    for c in results:
        c["groups"].sort(key=lambda x: (not x["full_fit"], len(x["days"]), x["earliest_start"] if x["earliest_start"] is not None else _NO_TIME, group_number_key(x["group_number"])))
        c["fitting_groups"] = len(c["groups"])
        c["full_fit_groups"] = sum(1 for x in c["groups"] if x["full_fit"])

    def by_name(c):
        return (c["course_name"].casefold(), c["course_code"])

    sort_keys = {
        "best": lambda c: (-c["full_fit_groups"], -c["fitting_groups"], by_name(c)),
        "name": by_name,
        "earliest": lambda c: (min((x["earliest_start"] for x in c["groups"] if x["earliest_start"] is not None), default=_NO_TIME), by_name(c)),
        "fewest_days": lambda c: (min(len(x["days"]) for x in c["groups"]), by_name(c)),
        "capacity": lambda c: (-max((x["capacity"] or 0) for x in c["groups"]), by_name(c)),
    }
    results.sort(key=sort_keys[sort])
    return {"courses": results, "course_count": len(results), "group_count": sum(c["fitting_groups"] for c in results)}
