"""
Flask dashboard: live activity, course list, background discovery loop, real-time notifications.
Run: python3 app_dashboard.py  (then open http://127.0.0.1:5001)
"""
import json
import os
import subprocess
import sys
import threading
import time

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from datetime import datetime
from io import BytesIO

from flask import Flask, Response, jsonify, render_template_string, request

from db import (
    init_db,
    get_activities,
    get_courses,
    get_course_with_groups,
    delete_all_courses,
    get_notifications,
    log_activity,
    get_chooser_paused,
    set_chooser_paused,
    get_discovery_paused,
    set_discovery_paused,
    get_discovery_start_id,
    get_discovery_end_id,
    get_last_processed_id,
    request_discovery_reset,
    get_discovery_stats,
    get_chooser_stats,
    get_chooser_start_at,
    get_chooser_targets,
    get_chooser_targets_enriched,
    add_chooser_target,
    delete_chooser_target,
    get_settings_for_edit,
    set_settings_from_dict,
    prune_old_activity_log,
    prune_old_notifications,
    get_credentials_status,
    set_credentials,
    get_groups_with_course_info,
    get_groups_with_schedule,
    GEORGIAN_DAYS,
)
from schedule_finder import find_courses, parse_availability

app = Flask(__name__)
_discovery_process = None  # Popen when background sync is running

# Project root (where discovery.py and main.py live)
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def build_excel_export():
    """Build Excel workbook with courses, groups, activity log, notifications, chooser targets."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    bold = Font(bold=True)

    # Sheet 1: Courses
    ws_courses = wb.active
    ws_courses.title = "Courses"
    ws_courses.append(["ID", "URL", "Name", "Code", "Semester", "Discovered", "Updated", "Groups count"])
    for c in ws_courses[1]:
        c.font = bold
    courses = get_courses(search=None, limit=10000)
    for c in courses:
        ws_courses.append([
            c.get("id"),
            c.get("url", ""),
            c.get("name", ""),
            c.get("course_code", ""),
            c.get("semester_text", ""),
            c.get("discovered_at", ""),
            c.get("updated_at", ""),
            c.get("groups_count", 0),
        ])

    # Sheet 2: Groups
    ws_groups = wb.create_sheet("Groups")
    ws_groups.append(["Course ID", "Course URL", "Course Name", "Code", "Group", "Lecturer", "Capacity", "Schedule"])
    for c in ws_groups[1]:
        c.font = bold
    for g in get_groups_with_course_info():
        ws_groups.append([
            g.get("course_id"),
            g.get("course_url", ""),
            g.get("course_name", ""),
            g.get("course_code", ""),
            g.get("group_number", ""),
            g.get("lecturer_name", ""),
            g.get("capacity"),
            g.get("schedule", ""),
        ])

    # Sheet 3: Activity log
    ws_activity = wb.create_sheet("Activity log")
    ws_activity.append(["ID", "Time", "Message", "Detail"])
    for c in ws_activity[1]:
        c.font = bold
    for a in get_activities(limit=5000):
        ws_activity.append([
            a.get("id"),
            a.get("created_at", ""),
            a.get("message", ""),
            a.get("detail", ""),
        ])

    # Sheet 4: Notifications (course updates, new, chosen)
    ws_notif = wb.create_sheet("Notifications")
    ws_notif.append(["ID", "Time", "Type", "Course", "URL", "Message", "Before", "After"])
    for c in ws_notif[1]:
        c.font = bold
    for n in get_notifications(since_id=0, limit=5000):
        ws_notif.append([
            n.get("id"),
            n.get("created_at", ""),
            n.get("change_type", ""),
            n.get("course_name", ""),
            n.get("course_url", ""),
            n.get("message", ""),
            (n.get("before_json") or "")[:500] if n.get("before_json") else "",
            (n.get("after_json") or "")[:500] if n.get("after_json") else "",
        ])

    # Sheet 5: Chooser targets
    ws_targets = wb.create_sheet("Chooser targets")
    ws_targets.append(["ID", "Course URL", "Group", "Course Name", "Lecturer", "Created"])
    for c in ws_targets[1]:
        c.font = bold
    for t in get_chooser_targets_enriched():
        ws_targets.append([
            t.get("id"),
            t.get("course_url", ""),
            t.get("group_number", ""),
            t.get("course_name", ""),
            t.get("lecturer_name", ""),
            t.get("created_at", ""),
        ])

    # Auto-adjust column widths
    for ws in wb.worksheets:
        for col in range(1, ws.max_column + 1):
            ws.column_dimensions[get_column_letter(col)].width = min(50, max(12, len(str(ws.cell(1, col).value or "")) + 2))

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def start_background_sync():
    """Start discovery loop in a background subprocess (runs until dashboard stops)."""
    global _discovery_process
    if _discovery_process is not None and _discovery_process.poll() is None:
        return False, "Already running"
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONPATH"] = PROJECT_ROOT
    _discovery_process = subprocess.Popen(
        [sys.executable, "-c", "from discovery import run_discovery_loop; run_discovery_loop()"],
        cwd=PROJECT_ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    log_activity("Background sync started", "Discovery loop running (START_ID–END_ID). Log in in Chrome if it opens.")
    return True, "Background sync started. It will loop until you stop the dashboard."


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="dark">
  <title>BTU Auto-chooser Dashboard</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
  <style>
    :root {
      color-scheme: dark;
      --bg: #0f1419;
      --bg-card: #161d26;
      --bg-elevated: #1c252f;
      --border: #2a3544;
      --border-focus: #3b82f6;
      --text: #f1f5f9;
      --text-muted: #a3b1c6;
      --text-dim: #8b9bb0;
      --accent: #38bdf8;
      --accent-hover: #7dd3fc;
      --success: #34d399;
      --success-soft: rgba(52, 211, 153, 0.15);
      --warn: #fbbf24;
      --danger: #f87171;
      --danger-soft: rgba(248, 113, 113, 0.12);
      --radius: 12px;
      --radius-sm: 8px;
      --shadow: 0 4px 20px rgba(0,0,0,0.25);
    }
    * { box-sizing: border-box; }
    a { color: var(--accent); text-decoration: none; }
    a:hover { color: var(--accent-hover); text-decoration: underline; }
    select, option { background: var(--bg-card); color: var(--text); }
    .panel-desc, .groups-list .schedule, .target-card-schedule, .activity-detail, .notif-diff, .settings-note { color: var(--text-muted); }
    body {
      font-family: 'Plus Jakarta Sans', system-ui, sans-serif;
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      min-height: 100vh;
    }
    .app { max-width: 1200px; margin: 0 auto; padding: 28px 24px; }
    .header {
      margin-bottom: 28px;
      padding-bottom: 20px;
      border-bottom: 1px solid var(--border);
    }
    .header h1 {
      font-size: 1.75rem;
      font-weight: 700;
      margin: 0;
      color: var(--text);
      letter-spacing: -0.02em;
    }
    .header p { margin: 6px 0 0 0; color: var(--text-muted); font-size: 0.9rem; }
    .grid-2 { display: flex; flex-direction: row; gap: 20px; align-items: flex-start; }
    .grid-2 > * { flex: 1 1 0; min-width: 0; }
    .grid-2 > .panel.activity-panel { display: flex; flex-direction: column; overflow: hidden; box-sizing: border-box; }
    .grid-2 > .panel.activity-panel #activity { flex: 1; min-height: 0; overflow-y: auto; }
    @media (max-width: 900px) { .grid-2 { flex-direction: column; } .grid-2 > .panel.activity-panel { height: auto !important; max-height: none !important; } }
    .controls-stack { display: flex; flex-direction: column; gap: 20px; }
    .panel {
      background: var(--bg-card);
      border-radius: var(--radius);
      padding: 20px;
      margin-bottom: 20px;
      border: 1px solid var(--border);
      box-shadow: var(--shadow);
    }
    .panel h2 {
      font-size: 0.8rem;
      font-weight: 600;
      margin: 0 0 14px 0;
      color: var(--text-muted);
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }
    .panel-desc { font-size: 0.85rem; color: var(--text-dim); margin: -8px 0 12px 0; }
    #activity {
      overflow-y: auto;
      font-size: 0.875rem;
      border-radius: var(--radius-sm);
      background: var(--bg);
    }
    .activity-item {
      padding: 10px 14px;
      border-bottom: 1px solid var(--border);
      display: flex;
      gap: 14px;
      align-items: flex-start;
    }
    .activity-item:last-child { border-bottom: none; }
    .activity-time { color: var(--text-dim); flex-shrink: 0; font-size: 0.8rem; }
    .activity-msg { color: var(--text); font-weight: 500; }
    .activity-detail { color: var(--text-muted); font-size: 0.8rem; margin-top: 2px; }
    .btn {
      padding: 10px 20px;
      border-radius: var(--radius-sm);
      border: none;
      font-size: 0.9rem;
      font-weight: 600;
      cursor: pointer;
      font-family: inherit;
      transition: transform 0.12s ease, box-shadow 0.2s ease;
    }
    .btn:hover { transform: translateY(-1px); }
    .btn:active { transform: translateY(0); }
    .btn-primary {
      background: linear-gradient(135deg, #0ea5e9 0%, #0284c7 100%);
      color: white;
      box-shadow: 0 2px 10px rgba(14, 165, 233, 0.35);
    }
    .btn-primary:hover { box-shadow: 0 4px 16px rgba(14, 165, 233, 0.45); }
    .btn-primary:disabled { opacity: 0.5; cursor: not-allowed; transform: none; }
    .btn-secondary {
      background: var(--bg-elevated);
      color: var(--text-muted);
      border: 1px solid var(--border);
    }
    .btn-secondary:hover { background: #25303d; color: var(--text); }
    .btn-danger {
      background: var(--danger-soft);
      color: var(--danger);
      border: 1px solid rgba(248, 113, 113, 0.35);
    }
    .btn-danger:hover { background: rgba(248, 113, 113, 0.2); color: #fca5a5; }
    .filter-row th { padding: 8px 14px; vertical-align: middle; }
    .filter-check { display: block; font-size: 0.75rem; color: var(--text-muted); cursor: pointer; margin-top: 6px; }
    .filter-check input { margin-right: 8px; vertical-align: middle; accent-color: var(--accent); }
    .col-filter {
      width: 100%;
      padding: 8px 12px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 0.85rem;
      font-family: inherit;
      transition: border-color 0.2s, box-shadow 0.2s;
    }
    .col-filter:focus { outline: none; border-color: var(--border-focus); box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.2); }
    .col-filter::placeholder { color: var(--text-dim); }
    .courses-table {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: 0.9rem;
      border-radius: var(--radius);
      overflow: hidden;
      background: var(--bg-card);
      border: 1px solid var(--border);
    }
    .courses-table thead { background: var(--bg-elevated); }
    .courses-table thead tr:first-child th {
      padding: 16px 18px;
      color: var(--text-muted);
      font-weight: 600;
      font-size: 0.75rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      border-bottom: 1px solid var(--border);
    }
    .courses-table .filter-row th { padding: 10px 18px; border-bottom: 1px solid var(--border); background: var(--bg); }
    .courses-table tbody tr.course-data-row { background: var(--bg-card); transition: background 0.15s ease; }
    .courses-table tbody tr.course-data-row:hover { background: var(--bg-elevated); }
    .courses-table tbody tr.course-data-row td {
      padding: 14px 18px;
      border-bottom: 1px solid var(--border);
      vertical-align: middle;
    }
    .courses-table tbody tr.course-data-row td:first-child { font-weight: 600; color: var(--accent); font-variant-numeric: tabular-nums; }
    .courses-table a { color: var(--accent); text-decoration: none; font-weight: 500; }
    .courses-table a:hover { color: var(--accent-hover); text-decoration: underline; }
    .btn-link { background: none; border: none; color: var(--accent); cursor: pointer; font-size: inherit; font-family: inherit; padding: 0; text-decoration: none; font-weight: 500; }
    .btn-link:hover { text-decoration: underline; color: var(--accent-hover); }
    .btn-link.details-btn {
      padding: 8px 14px;
      border-radius: var(--radius-sm);
      background: var(--bg-elevated);
      color: var(--text-muted);
      font-size: 0.85rem;
      border: 1px solid var(--border);
    }
    .btn-link.details-btn:hover { background: var(--border); color: var(--text); }
    .badge {
      display: inline-block;
      padding: 5px 12px;
      border-radius: 20px;
      font-size: 0.8rem;
      font-weight: 600;
      background: var(--bg-elevated);
      color: var(--text-muted);
      border: 1px solid var(--border);
    }
    .sync-status { font-size: 0.85rem; color: var(--text-muted); margin-top: 8px; }
    .sync-status.error { color: var(--danger); }
    tr.course-detail-row { background: var(--bg); }
    tr.course-detail-row td { padding: 0; border-bottom: 1px solid var(--border); vertical-align: top; }
    .course-detail-cell {
      padding: 20px 20px 20px 28px;
      border-left: 4px solid var(--accent);
      background: linear-gradient(90deg, rgba(56, 189, 248, 0.06) 0%, transparent 100%);
    }
    .course-detail-cell h4 { margin: 0 0 14px 0; font-size: 0.8rem; color: var(--text-dim); font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; }
    .groups-list { list-style: none; padding: 0; margin: 0; font-size: 0.875rem; }
    .groups-list li { padding: 10px 0; color: var(--text-muted); border-bottom: 1px solid var(--border); }
    .groups-list li:last-child { border-bottom: none; }
    .groups-list .schedule { display: block; margin-top: 4px; font-size: 0.8rem; color: var(--text-dim); }
    .courses-pagination {
      display: flex; align-items: center; gap: 16px; flex-wrap: wrap;
      margin-top: 14px; padding: 12px 0; border-top: 1px solid var(--border);
      font-size: 0.875rem; color: var(--text-muted);
    }
    .courses-pagination .pagination-info { margin-right: 8px; }
    .courses-pagination select {
      padding: 6px 10px; border-radius: var(--radius-sm); border: 1px solid var(--border);
      background: var(--bg); color: var(--text); font-size: 0.85rem; font-family: inherit;
    }
    .courses-pagination .btn-pag { padding: 6px 14px; font-size: 0.85rem; }
    .courses-pagination .btn-pag:disabled { opacity: 0.5; cursor: not-allowed; }
    .notif {
      padding: 14px 16px;
      margin-bottom: 10px;
      border-radius: var(--radius-sm);
      background: var(--bg-elevated);
      border: 1px solid var(--border);
      border-left-width: 4px;
    }
    .notif.new { border-left-color: var(--success); background: var(--success-soft); }
    .notif.updated { border-left-color: var(--accent); }
    .notif-time { color: var(--text-dim); font-size: 0.8rem; margin-bottom: 4px; }
    .notif-diff { margin-top: 8px; font-size: 0.8rem; }
    .notif-before { color: var(--text-muted); }
    .notif-after { color: var(--text-muted); }
    .notif-removed { color: var(--danger); }
    .notif-added { color: var(--success); }
    .notif-panel { max-height: 180px; overflow-y: auto; font-size: 0.875rem; }
    .targets-add { margin-top: 16px; }
    .targets-add h3 { font-size: 0.85rem; font-weight: 600; color: var(--text-muted); margin: 0 0 10px 0; }
    .targets-add input[type="text"] {
      padding: 10px 14px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 0.9rem;
      font-family: inherit;
      margin-bottom: 8px;
      margin-right: 10px;
      width: 100%;
      max-width: 400px;
    }
    .targets-add input:focus { outline: none; border-color: var(--border-focus); }
    .searchable-wrap { position: relative; display: inline-block; margin-right: 10px; margin-bottom: 10px; }
    .searchable-input {
      padding: 10px 14px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      width: 280px;
      font-family: inherit;
      font-size: 0.9rem;
    }
    .searchable-input:focus { outline: none; border-color: var(--border-focus); }
    .targets-add .searchable-input { width: 420px; max-width: 100%; }
    #targetGroupSearch { width: 360px !important; }
    .searchable-results {
      position: absolute;
      left: 0;
      top: 100%;
      z-index: 100;
      max-height: 340px;
      overflow-y: auto;
      width: max-content;
      min-width: 100%;
      max-width: min(560px, 88vw);
      background: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      margin-top: 4px;
      box-shadow: var(--shadow);
      display: none;
    }
    .searchable-results li.active { background: var(--bg-elevated); }
    /* Schedule finder */
    .finder-days { display: flex; flex-wrap: wrap; gap: 8px; margin: 4px 0 14px 0; }
    .finder-day { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 8px 10px; min-width: 132px; background: var(--bg); }
    .finder-day.on { border-color: var(--accent); background: var(--bg-elevated); }
    .finder-day label { display: flex; align-items: center; gap: 8px; font-size: 0.9rem; color: var(--text); cursor: pointer; }
    .finder-day label input { accent-color: var(--accent); width: 16px; height: 16px; }
    .finder-times { display: none; gap: 6px; margin-top: 8px; align-items: center; }
    .finder-day.on .finder-times { display: flex; }
    .finder-times input { width: 68px; padding: 6px 8px; border-radius: 6px; border: 1px solid var(--border); background: var(--bg-card); color: var(--text); font-size: 0.85rem; font-family: inherit; }
    .finder-times span { color: var(--text-dim); font-size: 0.85rem; }
    .finder-controls { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; margin-bottom: 14px; }
    .finder-controls label { font-size: 0.875rem; color: var(--text-muted); display: inline-flex; align-items: center; gap: 6px; }
    .finder-controls input[type="text"] { padding: 9px 12px; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--bg); color: var(--text); font-family: inherit; font-size: 0.9rem; min-width: 220px; }
    .finder-controls select { padding: 8px 10px; border-radius: var(--radius-sm); border: 1px solid var(--border); font-family: inherit; font-size: 0.875rem; }
    .finder-summary { font-size: 0.875rem; color: var(--text-muted); margin: 10px 0; }
    .finder-results { display: flex; flex-direction: column; gap: 12px; max-height: 620px; overflow-y: auto; }
    .fc { border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--bg); overflow: hidden; flex-shrink: 0; }
    .fc-head { padding: 12px 14px; background: var(--bg-elevated); }
    .fc-code { color: var(--accent); font-weight: 700; font-variant-numeric: tabular-nums; }
    .fc-name { color: var(--text); font-weight: 500; }
    .fc-sub { color: var(--text-muted); font-size: 0.8rem; margin-top: 2px; }
    .fg { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 11px 14px; border-top: 1px solid var(--border); }
    .fg-main { min-width: 0; }
    .fg-title { color: var(--text); font-size: 0.9rem; }
    .fg-title b { color: var(--accent); }
    .fg-sched { color: var(--text-muted); font-size: 0.85rem; margin-top: 4px; display: flex; flex-wrap: wrap; gap: 4px 10px; }
    .fg-sched .miss { color: var(--warn); }
    .fg-cap { display: inline-block; margin-left: 6px; padding: 1px 8px; border-radius: 999px; background: var(--bg-elevated); color: var(--text-muted); font-size: 0.75rem; }
    .fg-clash { color: var(--danger); font-size: 0.8rem; margin-top: 4px; }
    .fg-actions { flex-shrink: 0; }
    .fg-badge { display: inline-block; padding: 5px 10px; border-radius: var(--radius-sm); font-size: 0.8rem; font-weight: 600; }
    .fg-badge.full { background: var(--success-soft); color: var(--success); }
    .fg-queued { color: var(--success); font-size: 0.8rem; font-weight: 600; }
    .searchable-results.visible { display: block; }
    .searchable-results li { padding: 12px 14px; cursor: pointer; border-bottom: 1px solid var(--border); font-size: 0.9rem; list-style: none; transition: background 0.15s; }
    .searchable-results li:hover { background: var(--bg-elevated); }
    .searchable-results li small { color: var(--text-dim); display: block; margin-top: 2px; font-size: 0.8rem; }
    .searchable-results li.no-hover { cursor: default; color: var(--text-dim); }
    .targets-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 14px; }
    .target-card {
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      padding: 16px 18px;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
    }
    .target-card-main { flex: 1; min-width: 0; }
    .target-card-title { font-weight: 600; font-size: 1rem; color: var(--text); margin-bottom: 4px; }
    .target-card-title a { color: var(--accent); text-decoration: none; }
    .target-card-title a:hover { text-decoration: underline; }
    .target-card-meta { font-size: 0.85rem; color: var(--text-muted); margin-bottom: 8px; }
    .target-card-group { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
    .target-card-badge { padding: 4px 10px; border-radius: 20px; font-size: 0.8rem; font-weight: 600; background: var(--bg-elevated); color: var(--accent); border: 1px solid var(--border); }
    .target-card-lecturer { font-size: 0.85rem; color: var(--text-muted); }
    .target-card-schedule { font-size: 0.8rem; color: var(--text-dim); margin-top: 8px; }
    .target-card-schedule span { display: inline-block; margin-right: 12px; margin-bottom: 4px; }
    .target-card-actions { flex-shrink: 0; }
    .targets-list .btn-remove { color: var(--danger); font-weight: 500; padding: 6px 12px; border-radius: var(--radius-sm); }
    .targets-list .btn-remove:hover { background: var(--danger-soft); color: #fca5a5; }
    .chooser-controls { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
    .settings-form { display: flex; flex-direction: column; gap: 14px; }
    .settings-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
    .settings-row label { min-width: 160px; font-size: 0.9rem; color: var(--text-muted); }
    .settings-row input[type="number"] { width: 100px; padding: 8px 12px; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--bg); color: var(--text); font-size: 0.9rem; }
    .settings-row input[type="checkbox"] { width: 18px; height: 18px; accent-color: var(--accent); }
    .settings-note { font-size: 0.8rem; color: var(--text-dim); margin-top: 8px; }
    .notif-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; }
    @media (max-width: 768px) { .notif-grid { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <div class="app">
    <header class="header" style="display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 16px;">
      <div>
        <h1>BTU Auto-chooser</h1>
        <p>Control the chooser, manage targets, and browse discovered courses.</p>
      </div>
      <a href="/api/export/excel" class="btn btn-secondary" download style="flex-shrink: 0; text-decoration: none;">
        Export to Excel
      </a>
    </header>

    <div class="grid-2">
      <div class="controls-stack" id="controlsStack">
        <div class="panel">
          <h2>Google credentials (BTU login)</h2>
          <p class="panel-desc">Stored encrypted in DB. Required for classroom.btu.edu.ge. For 2FA use an <a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noopener">App Password</a>.</p>
          <div id="credentialsStatus" class="sync-status"></div>
          <div class="credentials-form" style="margin-top: 12px;">
            <input type="email" id="credEmail" placeholder="BTU email (e.g. name@btu.edu.ge)" style="padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); background: var(--bg); color: var(--text); width: 100%; max-width: 360px; margin-bottom: 8px; display: block;">
            <input type="password" id="credPassword" placeholder="Password or App Password" style="padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); background: var(--bg); color: var(--text); width: 100%; max-width: 360px; margin-bottom: 10px; display: block;">
            <button type="button" class="btn btn-primary" onclick="saveCredentials()">Save credentials</button>
            <span id="credentialsSaveStatus" class="sync-status" style="margin-left: 10px;"></span>
          </div>
        </div>
        <div class="panel">
          <h2>Course chooser</h2>
          <p class="panel-desc">Runs in the main process. Pause when you need the browser.</p>
          <div class="chooser-controls">
            <button type="button" class="btn btn-primary" id="chooserPauseBtn" onclick="chooserPause()">Pause chooser</button>
            <button type="button" class="btn btn-secondary" id="chooserResumeBtn" onclick="chooserResume()" style="display:none;">Resume chooser</button>
            <span id="chooserStatus" class="sync-status"></span>
          </div>
          <div class="settings-form" style="margin-top: 14px;">
            <div class="settings-row">
              <label for="chooserStartAt">Start choosing at</label>
              <input type="datetime-local" id="chooserStartAt">
              <button type="button" class="btn btn-secondary btn-pag" onclick="clearChooserStart()">Now</button>
            </div>
            <div class="settings-row">
              <label for="chooserPrelogin">Pre-login (min before)</label>
              <input type="number" id="chooserPrelogin" min="0" max="120" step="1" placeholder="3">
            </div>
            <p class="settings-note">Leave the time empty to choose immediately when resumed. On the scheduled day the chooser logs in early, waits out the outage, and keeps retrying (re-login, browser restart) until every target is chosen.</p>
            <div class="chooser-controls">
              <button type="button" class="btn btn-primary" onclick="saveChooserSchedule()">Save schedule</button>
              <span id="chooserScheduleStatus" class="sync-status"></span>
            </div>
          </div>
          <div id="chooserPhase" class="sync-status"></div>
        </div>
        <div class="panel">
          <h2>Course discovery</h2>
          <p class="panel-desc">Background crawler that finds new courses and detects group changes. Pause to stop syncing.</p>
          <div class="chooser-controls">
            <button type="button" class="btn btn-primary" id="discoveryPauseBtn" onclick="discoveryPause()">Pause discovery</button>
            <button type="button" class="btn btn-secondary" id="discoveryResumeBtn" onclick="discoveryResume()" style="display:none;">Resume discovery</button>
            <button type="button" class="btn btn-secondary" id="discoveryResetBtn" onclick="discoveryReset()">Reset index</button>
            <span id="discoveryStatus" class="sync-status"></span>
          </div>
          <div id="discoverySpeed" class="sync-status"></div>
        </div>
        <div class="panel">
          <h2>Settings</h2>
          <p class="panel-desc">Chooser and discovery options. Stored in DB; overrides .env when set.</p>
          <div class="settings-form">
            <div class="settings-row">
              <label for="settingChooserRetry">Chooser retry (sec)</label>
              <input type="number" id="settingChooserRetry" min="0.3" max="10" step="0.1" placeholder="1.0">
            </div>
            <div class="settings-row">
              <label for="settingDiscoveryStart">Discovery start ID</label>
              <input type="number" id="settingDiscoveryStart" min="1" placeholder="1">
            </div>
            <div class="settings-row">
              <label for="settingDiscoveryEnd">Discovery end ID</label>
              <input type="number" id="settingDiscoveryEnd" min="1" placeholder="800">
            </div>
            <div class="settings-row">
              <label for="settingDiscoveryWorkers">Discovery workers</label>
              <input type="number" id="settingDiscoveryWorkers" min="1" max="8" step="1" placeholder="4">
            </div>
            <div class="settings-row">
              <label for="settingDiscoveryDelay">Discovery delay (sec)</label>
              <input type="number" id="settingDiscoveryDelay" min="0.1" max="10" step="0.05" placeholder="0.35">
            </div>
            <div class="settings-row">
              <label for="settingSingleTab">Single tab</label>
              <input type="checkbox" id="settingSingleTab">
            </div>
            <div class="settings-row">
              <label for="settingHeadless">Headless</label>
              <input type="checkbox" id="settingHeadless">
            </div>
            <p class="settings-note">SINGLE_TAB and HEADLESS apply after restarting the chooser app. Discovery workers and delay apply within a few seconds.</p>
            <div class="chooser-controls">
              <button type="button" class="btn btn-primary" onclick="saveSettings()">Save settings</button>
              <span id="settingsStatus" class="sync-status"></span>
            </div>
          </div>
        </div>
      </div>
      <div class="panel activity-panel">
        <h2>Live activity</h2>
        <div id="activity">Loading…</div>
      </div>
    </div>

    <div class="notif-grid">
      <div class="panel">
        <h2>Course changes</h2>
        <p class="panel-desc">Group/lecturer/capacity changed.</p>
        <div id="notificationsUpdated" class="notif-panel"></div>
      </div>
      <div class="panel">
        <h2>New courses</h2>
        <p class="panel-desc">Newly discovered courses.</p>
        <div id="notificationsNew" class="notif-panel"></div>
      </div>
      <div class="panel">
        <h2>Chosen by auto-chooser</h2>
        <p class="panel-desc">Successfully selected (არჩევა).</p>
        <div id="notificationsChosen" class="notif-panel"></div>
      </div>
    </div>

    <div class="panel">
      <h2>Find courses by your schedule</h2>
      <p class="panel-desc">Pick the days you're free (and, optionally, an hour range per day), then add the groups that fit straight to auto-choose. Leave a day's times empty to allow the whole day.</p>
      <div class="finder-days" id="finderDays"></div>
      <div class="finder-controls">
        <label>Fit
          <select id="finderMode">
            <option value="all">Every class fits</option>
            <option value="any">Any class fits</option>
          </select>
        </label>
        <label>Sort
          <select id="finderSort">
            <option value="best">Best fit</option>
            <option value="earliest">Earliest start</option>
            <option value="fewest_days">Fewest days</option>
            <option value="capacity">Most seats</option>
            <option value="name">Name</option>
          </select>
        </label>
        <input type="text" id="finderQuery" placeholder="Filter by course, code or lecturer…">
        <label><input type="checkbox" id="finderHideConflicts"> Hide clashes with my targets</label>
        <button type="button" class="btn btn-primary" onclick="runFinder()">Find courses</button>
      </div>
      <div id="finderSummary" class="finder-summary"></div>
      <div id="finderResults" class="finder-results"></div>
    </div>

    <div class="panel">
      <h2>Courses to auto-choose</h2>
      <p class="panel-desc">Add manually or pick from discovered courses below.</p>
      <div id="targetsList"></div>
      <div class="targets-add">
        <h3>Add manually</h3>
        <input type="text" id="targetUrl" placeholder="Course URL (e.g. https://classroom.btu.edu.ge/...)">
        <input type="text" id="targetGroup" placeholder="Group (e.g. 1 or 2.1)" style="width: 140px;">
        <button type="button" class="btn btn-primary" onclick="addTargetManual()">Add</button>
      </div>
      <div class="targets-add">
        <h3>Add from discovered courses</h3>
        <div class="searchable-wrap">
          <input type="text" id="targetCourseSearch" class="searchable-input" placeholder="Search courses…" autocomplete="off">
          <ul id="targetCourseResults" class="searchable-results"></ul>
        </div>
        <div class="searchable-wrap" id="targetGroupWrap" style="display: none;">
          <input type="text" id="targetGroupSearch" class="searchable-input" placeholder="Search groups…" autocomplete="off" style="width: 200px;">
          <ul id="targetGroupResults" class="searchable-results"></ul>
        </div>
        <span id="targetSelectedCourse" class="sync-status" style="margin-right: 10px;"></span>
        <button type="button" class="btn btn-primary" id="addFromCourseBtn" onclick="addTargetFromCourse()" disabled>Add</button>
      </div>
    </div>

    <div class="panel">
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;">
        <h2>Courses</h2>
        <div style="display: flex; align-items: center; gap: 12px;">
          <span id="coursesEraseStatus" class="sync-status" style="margin-top: 0;"></span>
          <button type="button" class="btn btn-danger" id="eraseCoursesBtn" onclick="eraseCourses()">Erase all courses</button>
        </div>
      </div>
      <div id="coursesContainer" style="margin-top: 8px;">
      <table class="courses-table" id="coursesTable">
        <thead>
          <tr><th>Index</th><th>Course</th><th>Code</th><th>Groups</th><th>Semester</th><th style="width:100px;"></th></tr>
          <tr class="filter-row">
            <th><input type="text" id="filterIndex" placeholder="Filter…" class="col-filter"></th>
            <th><input type="text" id="filterCourse" placeholder="Filter…" class="col-filter"></th>
            <th><input type="text" id="filterCode" placeholder="Filter…" class="col-filter"></th>
            <th><input type="text" id="filterGroups" placeholder="Filter…" class="col-filter" style="margin-bottom: 4px;"><label class="filter-check"><input type="checkbox" id="filterGroupsNotNull"> Has groups</label></th>
            <th><input type="text" id="filterSemester" placeholder="Filter…" class="col-filter"></th>
            <th></th>
          </tr>
        </thead>
        <tbody id="coursesBody"></tbody>
      </table>
      <div id="coursesPagination" class="courses-pagination" style="display: none;"></div>
    </div>
    </div>
  </div>
  <script>
    function fmtTime(iso) {
      if (!iso) return '';
      const d = new Date(iso);
      return d.toLocaleTimeString() + ' ' + d.toLocaleDateString();
    }
    function loadActivities() {
      fetch('/api/activities').then(r => r.json()).then(data => {
        const el = document.getElementById('activity');
        if (!data.length) { el.innerHTML = '<span class="activity-detail">No activity yet.</span>'; return; }
        el.innerHTML = data.map(a => `
          <div class="activity-item">
            <span class="activity-time">${fmtTime(a.created_at)}</span>
            <span class="activity-msg">${escapeHtml(a.message)}</span>
            ${a.detail ? `<span class="activity-detail">${escapeHtml(a.detail)}</span>` : ''}
          </div>
        `).join('');
      }).catch(() => { document.getElementById('activity').innerHTML = 'Failed to load.'; });
    }
    function escapeHtml(s) {
      const div = document.createElement('div');
      div.textContent = s;
      return div.innerHTML;
    }
    function courseIndexFromUrl(url) {
      if (!url) return '';
      var m = url.match(/\/(\d+)\/?$/);
      return m ? m[1] : '';
    }
    var allCourses = [];
    var coursesPage = 1;
    var coursesPageSize = 20;
    function loadCourses() {
      fetch('/api/courses').then(r => r.json()).then(data => {
        allCourses = data || [];
        coursesPage = 1;
        renderCourses();
      }).catch(() => { allCourses = []; document.getElementById('coursesBody').innerHTML = '<tr><td colspan="6">Error loading courses.</td></tr>'; document.getElementById('coursesPagination').style.display = 'none'; });
    }
    function eraseCourses() {
      if (!confirm('Erase all discovered courses and their groups? This cannot be undone.\\n\\nNotifications and auto-choose targets are kept. Discovery re-adds courses as it scans; use Reset index to rescan from the start.')) return;
      var status = document.getElementById('coursesEraseStatus');
      status.textContent = 'Erasing…';
      fetch('/api/courses', { method: 'DELETE' })
        .then(function(r) { return r.json().then(function(data) { return r.ok ? data : Promise.reject(data); }); })
        .then(function(data) {
          status.textContent = 'Erased ' + data.deleted + ' course(s).';
          loadCourses();
          setTimeout(function() { status.textContent = ''; }, 4000);
        })
        .catch(function(err) { status.textContent = (err && err.error) || 'Erase failed'; });
    }
    function applyColumnFilters() {
      const fIndex = (document.getElementById('filterIndex').value || '').toLowerCase();
      const fCourse = (document.getElementById('filterCourse').value || '').toLowerCase();
      const fCode = (document.getElementById('filterCode').value || '').toLowerCase();
      const fGroups = (document.getElementById('filterGroups').value || '').toLowerCase();
      const fGroupsNotNull = document.getElementById('filterGroupsNotNull').checked;
      const fSemester = (document.getElementById('filterSemester').value || '').toLowerCase();
      return allCourses.filter(c => {
        const idx = courseIndexFromUrl(c.url).toLowerCase();
        const name = (c.name || c.url || '').toLowerCase();
        const code = (c.course_code || '').toLowerCase();
        const groups = String(c.groups_count != null ? c.groups_count : '-').toLowerCase();
        const semester = (c.semester_text || '').toLowerCase();
        if (fIndex && idx.indexOf(fIndex) === -1) return false;
        if (fCourse && name.indexOf(fCourse) === -1) return false;
        if (fCode && code.indexOf(fCode) === -1) return false;
        if (fGroupsNotNull && (c.groups_count == null || c.groups_count === 0)) return false;
        if (fGroups && groups.indexOf(fGroups) === -1) return false;
        if (fSemester && semester.indexOf(fSemester) === -1) return false;
        return true;
      });
    }
    function renderCourses() {
      const filtered = applyColumnFilters();
      const tbody = document.getElementById('coursesBody');
      const paginationEl = document.getElementById('coursesPagination');
      const total = filtered.length;
      if (!total) {
        tbody.innerHTML = '<tr><td colspan="6">No courses match filters.</td></tr>';
        paginationEl.style.display = 'none';
        return;
      }
      const totalPages = Math.max(1, Math.ceil(total / coursesPageSize));
      if (coursesPage > totalPages) coursesPage = totalPages;
      const start = (coursesPage - 1) * coursesPageSize;
      const pageRows = filtered.slice(start, start + coursesPageSize);
      tbody.innerHTML = pageRows.map(c => {
        var idx = courseIndexFromUrl(c.url) || '—';
        return '<tr class="course-data-row" data-course-id="' + c.id + '">' +
          '<td>' + escapeHtml(idx) + '</td>' +
          '<td><a href="' + escapeHtml(c.url) + '" target="_blank">' + escapeHtml(c.name || c.url) + '</a></td>' +
          '<td>' + escapeHtml(c.course_code || '') + '</td>' +
          '<td><span class="badge">' + (c.groups_count != null ? c.groups_count : '-') + '</span></td>' +
          '<td>' + escapeHtml((c.semester_text || '').slice(0, 30)) + '</td>' +
          '<td><button type="button" class="btn-link details-btn" data-course-id="' + c.id + '">Details</button></td>' +
        '</tr>';
      }).join('');
      paginationEl.style.display = 'flex';
      paginationEl.innerHTML =
        '<span class="pagination-info">' + (start + 1) + '–' + (start + pageRows.length) + ' of ' + total + '</span>' +
        '<label>Rows per page: <select id="coursesPageSizeSelect">' +
          [10, 20, 50, 100].map(function(n) { return '<option value="' + n + '"' + (coursesPageSize === n ? ' selected' : '') + '>' + n + '</option>'; }).join('') +
        '</select></label>' +
        '<button type="button" class="btn btn-secondary btn-pag" id="coursesPrev">Previous</button>' +
        '<span class="pagination-info">Page ' + coursesPage + ' of ' + totalPages + '</span>' +
        '<button type="button" class="btn btn-secondary btn-pag" id="coursesNext">Next</button>';
      document.getElementById('coursesPrev').disabled = coursesPage <= 1;
      document.getElementById('coursesNext').disabled = coursesPage >= totalPages;
      document.getElementById('coursesPrev').onclick = function() { if (coursesPage > 1) { coursesPage--; renderCourses(); } };
      document.getElementById('coursesNext').onclick = function() { if (coursesPage < totalPages) { coursesPage++; renderCourses(); } };
      document.getElementById('coursesPageSizeSelect').onchange = function() { coursesPageSize = parseInt(this.value, 10); coursesPage = 1; renderCourses(); };
    }
    function buildGroupsHtml(g) {
      if (!g || !g.length) return '<li>No groups</li>';
      return g.map(x => {
        var line = 'Group ' + escapeHtml(x.group_number) + ' — ' + escapeHtml(x.lecturer_name || '-') + (x.capacity != null ? ' (' + x.capacity + ')' : '');
        var sched = formatSchedule(x.schedule);
        return '<li>' + line + (sched ? '<span class="schedule">' + escapeHtml(sched) + '</span>' : '') + '</li>';
      }).join('');
    }
    function toggleCourseDetail(clickedRow, courseId) {
      var next = clickedRow.nextElementSibling;
      if (next && next.classList.contains('course-detail-row') && next.getAttribute('data-course-id') === String(courseId)) {
        next.remove();
        return;
      }
      var table = document.getElementById('coursesTable');
      var existingDetail = table.querySelector('tr.course-detail-row');
      if (existingDetail) existingDetail.remove();
      fetch('/api/courses/' + courseId).then(r => {
        if (!r.ok) return r.json().then(j => { throw new Error(j.error || 'Not found'); });
        return r.json();
      }).then(c => {
        var groupsHtml = buildGroupsHtml(c.groups || []);
        var cell = document.createElement('td');
        cell.colSpan = 6;
        cell.className = 'course-detail-cell';
        cell.innerHTML = '<h4>Groups &amp; schedule</h4><ul class="groups-list">' + groupsHtml + '</ul>';
        var detailRow = document.createElement('tr');
        detailRow.className = 'course-detail-row';
        detailRow.setAttribute('data-course-id', courseId);
        detailRow.appendChild(cell);
        clickedRow.parentNode.insertBefore(detailRow, clickedRow.nextSibling);
      }).catch(function(e) {
        var cell = document.createElement('td');
        cell.colSpan = 6;
        cell.className = 'course-detail-cell';
        cell.innerHTML = '<p class="sync-status error">' + escapeHtml(e.message || 'Failed to load.') + '</p>';
        var detailRow = document.createElement('tr');
        detailRow.className = 'course-detail-row';
        detailRow.setAttribute('data-course-id', courseId);
        detailRow.appendChild(cell);
        clickedRow.parentNode.insertBefore(detailRow, clickedRow.nextSibling);
      });
    }
    function formatSchedule(schedule) {
      if (!schedule || !schedule.length) return '';
      return schedule.map(function(s) {
        var parts = [];
        if (s.day) parts.push(s.day);
        if (s.time) parts.push(s.time);
        if (s.room) parts.push(s.room);
        return parts.join(', ');
      }).join('; ');
    }
    function formatGroupItem(x) {
      return (x.group_number || '') + ': ' + (x.lecturer_name || '-') + (x.capacity != null ? ' (' + x.capacity + ')' : '');
    }
    function formatGroups(g) {
      if (!g || !g.length) return '-';
      return g.map(formatGroupItem).join('; ');
    }
    function groupKey(g) {
      return (g.group_number || '') + '|' + (g.lecturer_name || '') + '|' + (g.capacity != null ? g.capacity : '');
    }
    function computeGroupDiff(before, after) {
      const setBefore = new Set(before.map(groupKey));
      const setAfter = new Set(after.map(groupKey));
      const removed = before.filter(function(g) { return !setAfter.has(groupKey(g)); });
      const added = after.filter(function(g) { return !setBefore.has(groupKey(g)); });
      const unchangedBefore = before.filter(function(g) { return setAfter.has(groupKey(g)); });
      const unchangedAfter = after.filter(function(g) { return setBefore.has(groupKey(g)); });
      return { removed, added, unchangedBefore, unchangedAfter };
    }
    function renderGroupItemHtml(x, cssClass) {
      var s = escapeHtml(formatGroupItem(x));
      return cssClass ? '<span class="' + cssClass + '">' + s + '</span>' : s;
    }
    function renderNotificationUpdated(n) {
      const before = n.before_json ? (typeof n.before_json === 'string' ? JSON.parse(n.before_json) : n.before_json) : [];
      const after = n.after_json ? (typeof n.after_json === 'string' ? JSON.parse(n.after_json) : n.after_json) : [];
      const diff = computeGroupDiff(before, after);
      var beforeParts = diff.unchangedBefore.map(function(x) { return renderGroupItemHtml(x, ''); });
      diff.removed.forEach(function(x) { beforeParts.push(renderGroupItemHtml(x, 'notif-removed')); });
      var afterParts = diff.unchangedAfter.map(function(x) { return renderGroupItemHtml(x, ''); });
      diff.added.forEach(function(x) { afterParts.push(renderGroupItemHtml(x, 'notif-added')); });
      var diffHtml = '';
      if (beforeParts.length) diffHtml += '<div class="notif-before">Before: ' + beforeParts.join('; ') + '</div>';
      if (afterParts.length) diffHtml += '<div class="notif-after">After: ' + afterParts.join('; ') + '</div>';
      return '<div class="notif updated"><span class="notif-time">' + fmtTime(n.created_at) + '</span> ' + escapeHtml(n.message || n.course_name || '') + (diffHtml ? '<div class="notif-diff">' + diffHtml + '</div>' : '') + '</div>';
    }
    function loadNotificationsUpdated() {
      fetch('/api/notifications?type=updated').then(function(r) { return r.json(); }).then(function(list) {
        const el = document.getElementById('notificationsUpdated');
        if (!list.length) { el.innerHTML = '<span class="activity-detail">None yet.</span>'; return; }
        el.innerHTML = list.map(renderNotificationUpdated).join('');
      });
    }
    function loadNotificationsNew() {
      fetch('/api/notifications?type=new').then(function(r) { return r.json(); }).then(function(list) {
        const el = document.getElementById('notificationsNew');
        if (!list.length) { el.innerHTML = '<span class="activity-detail">None yet.</span>'; return; }
        el.innerHTML = list.map(function(n) {
          const after = n.after_json ? (typeof n.after_json === 'string' ? JSON.parse(n.after_json) : n.after_json) : [];
          let diff = after.length ? '<div class="notif-after">' + escapeHtml(formatGroups(after)) + '</div>' : '';
          return '<div class="notif new"><span class="notif-time">' + fmtTime(n.created_at) + '</span> ' + escapeHtml(n.message || n.course_name || '') + diff + '</div>';
        }).join('');
      });
    }
    function loadNotificationsChosen() {
      fetch('/api/notifications?type=chooser_success').then(function(r) { return r.json(); }).then(function(list) {
        const el = document.getElementById('notificationsChosen');
        if (!list.length) { el.innerHTML = '<span class="activity-detail">None yet.</span>'; return; }
        el.innerHTML = list.map(function(n) {
          return '<div class="notif new"><span class="notif-time">' + fmtTime(n.created_at) + '</span> ' + escapeHtml(n.message || '') + '</div>';
        }).join('');
      });
    }
    function loadTargets() {
      fetch('/api/targets').then(function(r) { return r.json(); }).then(function(list) {
        const el = document.getElementById('targetsList');
        if (!list.length) { el.innerHTML = '<span class="activity-detail">No courses added. Add from above.</span>'; return; }
        el.innerHTML = '<ul class="targets-list">' + list.map(function(t) {
          var name = t.course_name || t.course_url || 'Course';
          var titleHtml = '<a href="' + escapeHtml(t.course_url) + '" target="_blank">' + escapeHtml(name) + '</a>';
          var meta = t.course_code ? escapeHtml(t.course_code) : (t.course_url ? escapeHtml(t.course_url.length > 55 ? t.course_url.slice(0, 55) + '…' : t.course_url) : '');
          meta = meta ? '<div class="target-card-meta">' + meta + '</div>' : '';
          var groupBadge = '<span class="target-card-badge">Group ' + escapeHtml(t.group_number) + '</span>';
          var lecturer = (t.lecturer_name ? '<div class="target-card-lecturer">' + escapeHtml(t.lecturer_name) + '</div>' : '');
          var sched = formatSchedule(t.schedule);
          var scheduleHtml = sched ? '<div class="target-card-schedule">' + sched.split('; ').map(function(s) { return '<span>' + escapeHtml(s) + '</span>'; }).join('') + '</div>' : '';
          return '<li class="target-card">' +
            '<div class="target-card-main">' +
              '<div class="target-card-title">' + titleHtml + '</div>' +
              meta +
              '<div class="target-card-group">' + groupBadge + '</div>' +
              lecturer +
              scheduleHtml +
            '</div>' +
            '<div class="target-card-actions"><button type="button" class="btn-link btn-remove" onclick="deleteTarget(' + t.id + ')">Remove</button></div>' +
          '</li>';
        }).join('') + '</ul>';
      });
    }
    function addTargetManual() {
      var url = (document.getElementById('targetUrl').value || '').trim();
      var group = (document.getElementById('targetGroup').value || '').trim();
      if (!url || !group) return;
      fetch('/api/targets', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ course_url: url, group_number: group }) }).then(function(r) { return r.json(); }).then(function() {
        document.getElementById('targetUrl').value = '';
        document.getElementById('targetGroup').value = '';
        loadTargets();
      }).catch(function() {});
    }
    var selectedCourseForTarget = null;
    var selectedGroupForTarget = null;
    var courseSearchTimer = null;
    var allGroupsForTarget = [];
    function addTargetFromCourse() {
      if (!selectedCourseForTarget || !selectedGroupForTarget) return;
      var url = selectedCourseForTarget.url;
      if (!url) return;
      fetch('/api/targets', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ course_url: url, group_number: selectedGroupForTarget }) }).then(function(r) { return r.json(); }).then(function() {
        loadTargets();
        selectedGroupForTarget = null;
        document.getElementById('addFromCourseBtn').disabled = true;
        document.getElementById('targetSelectedCourse').textContent = '';
      }).catch(function() {});
    }
    function deleteTarget(id) {
      fetch('/api/targets/' + id, { method: 'DELETE' }).then(function() { loadTargets(); });
    }
    function showCourseResults(query) {
      var el = document.getElementById('targetCourseResults');
      if (!query || query.length < 2) { el.classList.remove('visible'); el.innerHTML = ''; return; }
      fetch('/api/courses?search=' + encodeURIComponent(query)).then(function(r) { return r.json(); }).then(function(courses) {
        el.innerHTML = '';
        if (!courses.length) { el.innerHTML = '<li class="no-hover">No courses match.</li>'; }
        else courses.slice(0, 50).forEach(function(c) {
          var li = document.createElement('li');
          li.textContent = (c.name || c.url || '').slice(0, 80);
          if (c.course_code) { var sm = document.createElement('small'); sm.textContent = c.course_code; li.appendChild(sm); }
          li.dataset.id = c.id;
          li.dataset.url = c.url || '';
          li.dataset.name = c.name || '';
          li.onclick = function() {
            document.getElementById('targetCourseSearch').value = c.name || c.url || '';
            el.classList.remove('visible');
            selectedCourseForTarget = { id: c.id, url: c.url, name: c.name };
            selectedGroupForTarget = null;
            document.getElementById('targetGroupWrap').style.display = 'inline-block';
            document.getElementById('targetGroupSearch').value = '';
            document.getElementById('addFromCourseBtn').disabled = true;
            document.getElementById('targetSelectedCourse').textContent = 'Course selected. Choose a group below.';
            fetch('/api/courses/' + c.id).then(function(r) { return r.json(); }).then(function(full) {
              allGroupsForTarget = full.groups || [];
              filterGroupResults();
            });
          };
          el.appendChild(li);
        });
        el.classList.add('visible');
      });
    }
    function filterGroupResults() {
      var q = (document.getElementById('targetGroupSearch').value || '').toLowerCase();
      var list = allGroupsForTarget.filter(function(g) {
        var s = (g.group_number || '') + ' ' + (g.lecturer_name || '');
        return !q || s.toLowerCase().indexOf(q) !== -1;
      });
      var el = document.getElementById('targetGroupResults');
      el.innerHTML = '';
      list.forEach(function(g) {
        var li = document.createElement('li');
        var main = (g.group_number || '') + (g.lecturer_name ? ' — ' + g.lecturer_name : '') + (g.capacity != null ? ' (' + g.capacity + ')' : '');
        li.innerHTML = main;
        if (g.schedule && g.schedule.length) {
          var sm = document.createElement('small');
          sm.className = 'schedule';
          sm.style.display = 'block';
          sm.style.marginTop = '2px';
          sm.style.color = '#71717a';
          sm.textContent = formatSchedule(g.schedule);
          li.appendChild(sm);
        }
        li.dataset.group = g.group_number || '';
        li.onclick = function() {
          selectedGroupForTarget = g.group_number || '';
          document.getElementById('targetGroupSearch').value = (g.group_number || '') + (g.lecturer_name ? ' — ' + g.lecturer_name : '');
          el.classList.remove('visible');
          document.getElementById('targetSelectedCourse').textContent = (selectedCourseForTarget.name || selectedCourseForTarget.url) + ' → group ' + selectedGroupForTarget;
          document.getElementById('addFromCourseBtn').disabled = false;
        };
        el.appendChild(li);
      });
    }
    document.getElementById('targetCourseSearch').addEventListener('input', function() {
      clearTimeout(courseSearchTimer);
      var q = this.value.trim();
      courseSearchTimer = setTimeout(function() { showCourseResults(q); }, 280);
    });
    document.getElementById('targetCourseSearch').addEventListener('focus', function() {
      if (this.value.trim().length >= 2) showCourseResults(this.value.trim());
    });
    document.getElementById('targetGroupSearch').addEventListener('input', function() {
      filterGroupResults();
    });
    document.getElementById('targetGroupSearch').addEventListener('focus', function() {
      if (allGroupsForTarget.length) {
        filterGroupResults();
        document.getElementById('targetGroupResults').classList.add('visible');
      }
    });
    document.addEventListener('click', function(e) {
      if (!e.target.closest('.searchable-wrap')) {
        document.getElementById('targetCourseResults').classList.remove('visible');
        document.getElementById('targetGroupResults').classList.remove('visible');
      }
    });
    // ---- Schedule finder ----
    var FINDER_DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    function buildFinderDays() {
      var wrap = document.getElementById('finderDays');
      if (!wrap) return;
      wrap.innerHTML = FINDER_DAYS.map(function(name, i) {
        return '<div class="finder-day" id="fday-' + i + '">' +
          '<label><input type="checkbox" data-day="' + i + '" onchange="onFinderDayToggle(' + i + ')"> ' + name + '</label>' +
          '<div class="finder-times"><input type="time" id="ffrom-' + i + '"><span>–</span><input type="time" id="fto-' + i + '"></div>' +
        '</div>';
      }).join('');
    }
    function onFinderDayToggle(i) {
      var cb = document.querySelector('#fday-' + i + ' input[type="checkbox"]');
      document.getElementById('fday-' + i).classList.toggle('on', cb.checked);
    }
    function collectAvailability() {
      var av = {};
      FINDER_DAYS.forEach(function(_, i) {
        var cb = document.querySelector('#fday-' + i + ' input[type="checkbox"]');
        if (!cb || !cb.checked) return;
        var from = document.getElementById('ffrom-' + i).value;
        var to = document.getElementById('fto-' + i).value;
        av[i] = (from && to) ? [[from, to]] : [];
      });
      return av;
    }
    function minToHHMM(m) {
      if (m == null) return '';
      var h = Math.floor(m / 60), mm = m % 60;
      return (h < 10 ? '0' : '') + h + ':' + (mm < 10 ? '0' : '') + mm;
    }
    function formatFinderSchedule(sessions) {
      var byDay = {};
      (sessions || []).forEach(function(s) {
        if (s.day_index == null) return;
        (byDay[s.day_index] = byDay[s.day_index] || []).push(s);
      });
      var parts = [];
      Object.keys(byDay).map(Number).sort(function(a, b) { return a - b; }).forEach(function(d) {
        var ss = byDay[d].slice().sort(function(a, b) { return (a.start_min || 0) - (b.start_min || 0); });
        var merged = [];
        ss.forEach(function(s) {
          var last = merged[merged.length - 1];
          if (last && last.room === s.room && last.end_min === s.start_min && last.fits === s.fits) { last.end_min = s.end_min; }
          else { merged.push({ start_min: s.start_min, end_min: s.end_min, room: s.room, fits: s.fits }); }
        });
        merged.forEach(function(s) {
          var txt = FINDER_DAYS[d] + ' ' + minToHHMM(s.start_min) + '–' + minToHHMM(s.end_min) + (s.room ? ' ' + s.room : '');
          parts.push('<span class="' + (s.fits === false ? 'miss' : '') + '">' + escapeHtml(txt) + '</span>');
        });
      });
      return parts.join('');
    }
    function runFinder() {
      var payload = {
        availability: collectAvailability(),
        mode: document.getElementById('finderMode').value,
        sort: document.getElementById('finderSort').value,
        query: document.getElementById('finderQuery').value.trim(),
        hide_conflicts: document.getElementById('finderHideConflicts').checked
      };
      document.getElementById('finderSummary').textContent = 'Searching…';
      fetch('/api/schedule/find', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
        .then(function(r) { return r.json().then(function(d) { return r.ok ? d : Promise.reject(d); }); })
        .then(renderFinder)
        .catch(function(err) { document.getElementById('finderSummary').textContent = (err && err.error) || 'Search failed'; document.getElementById('finderResults').innerHTML = ''; });
    }
    function renderFinder(res) {
      var days = Object.keys(collectAvailability()).length;
      document.getElementById('finderSummary').textContent =
        res.course_count + ' course(s), ' + res.group_count + ' group(s) fit' + (days ? ' your ' + days + ' selected day(s)' : ' (no day filter)') + '.';
      document.getElementById('finderResults').innerHTML = (res.courses || []).map(function(c) {
        var groups = c.groups.map(function(g) {
          var title = '<span class="fg-title"><b>' + escapeHtml(g.group_number) + '</b>' + (g.lecturer_name ? ' ' + escapeHtml(g.lecturer_name) : '') +
            (g.capacity != null ? '<span class="fg-cap">' + g.capacity + ' seats</span>' : '') + '</span>';
          var sched = '<div class="fg-sched">' + formatFinderSchedule(g.sessions) + '</div>';
          var clash = (g.conflicts && g.conflicts.length) ? '<div class="fg-clash">Clashes with ' + escapeHtml(g.conflicts.join(', ')) + '</div>' : '';
          var action = g.queued ? '<span class="fg-queued">Queued ✓</span>'
            : '<button type="button" class="btn btn-primary btn-pag fg-add" data-url="' + encodeURIComponent(c.course_url) + '" data-group="' + encodeURIComponent(g.group_number) + '">Add</button>';
          var badge = g.full_fit ? '<span class="fg-badge full">fits</span> ' : '';
          return '<div class="fg"><div class="fg-main">' + title + sched + clash + '</div><div class="fg-actions">' + badge + action + '</div></div>';
        }).join('');
        return '<div class="fc"><div class="fc-head"><span class="fc-code">' + escapeHtml(c.course_code || '') + '</span> <span class="fc-name">' +
          escapeHtml(c.course_name || '') + '</span><div class="fc-sub">' + c.fitting_groups + ' of ' + c.total_groups + ' groups fit' +
          (c.semester_text ? ' · ' + escapeHtml(c.semester_text) : '') + '</div></div>' + groups + '</div>';
      }).join('') || '<div class="finder-summary">No courses match. Try fewer days, wider hours, or "Any class fits".</div>';
    }
    function addFinderTarget(url, group) {
      fetch('/api/targets', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ course_url: url, group_number: group }) })
        .then(function(r) { return r.json(); })
        .then(function() { loadTargets(); runFinder(); })
        .catch(function() {});
    }
    buildFinderDays();
    document.getElementById('finderQuery').addEventListener('keydown', function(e) { if (e.key === 'Enter') runFinder(); });
    document.getElementById('finderResults').addEventListener('click', function(e) {
      var b = e.target.closest('.fg-add');
      if (b) addFinderTarget(decodeURIComponent(b.dataset.url), decodeURIComponent(b.dataset.group));
    });

    loadActivities();
    loadCourses();
    loadNotificationsUpdated();
    loadNotificationsNew();
    loadNotificationsChosen();
    loadTargets();
    setInterval(loadActivities, 4000);
    setInterval(loadNotificationsUpdated, 4000);
    setInterval(loadNotificationsNew, 4000);
    setInterval(loadNotificationsChosen, 4000);
    setInterval(loadTargets, 5000);
    var evtSource = new EventSource('/api/notifications/stream');
    evtSource.onmessage = function(e) {
      var d = JSON.parse(e.data);
      if (d && d.length) { loadNotificationsUpdated(); loadNotificationsNew(); loadNotificationsChosen(); }
    };
    document.getElementById('targetCourseResults').addEventListener('click', function(e) { e.stopPropagation(); });
    document.getElementById('targetGroupResults').addEventListener('click', function(e) { e.stopPropagation(); });
    ['filterIndex','filterCourse','filterCode','filterGroups','filterSemester'].forEach(function(id) {
      document.getElementById(id).addEventListener('input', function() { coursesPage = 1; renderCourses(); });
    });
    document.getElementById('filterGroupsNotNull').addEventListener('change', function() { coursesPage = 1; renderCourses(); });
    document.getElementById('coursesContainer').addEventListener('click', function(e) {
      const btn = e.target.closest('.btn-link.details-btn[data-course-id]');
      if (btn) {
        e.preventDefault();
        var row = btn.closest('tr.course-data-row');
        if (row) toggleCourseDetail(row, parseInt(btn.getAttribute('data-course-id'), 10));
      }
    });
    function chooserPause() {
      fetch('/api/chooser/pause', { method: 'POST' }).then(function(r) { return r.json(); }).then(function() { loadChooserStatus(); });
    }
    function chooserResume() {
      fetch('/api/chooser/resume', { method: 'POST' }).then(function(r) { return r.json(); }).then(function() { loadChooserStatus(); });
    }
    var chooserScheduleLoaded = false;
    var CHOOSER_PHASE_LABEL = {
      scheduled: 'Waiting for start time', prelogin: 'Pre-login (warming session)', logging_in: 'Logging in',
      waiting_site: 'Waiting for BTU to respond', restarting: 'Restarting browser', choosing: 'Choosing',
      paused: 'Paused', done: 'All targets chosen', idle: 'Idle'
    };
    function loadChooserStatus() {
      fetch('/api/chooser/status').then(function(r) { return r.json(); }).then(function(s) {
        var paused = s.paused;
        document.getElementById('chooserPauseBtn').style.display = paused ? 'none' : 'inline-block';
        document.getElementById('chooserResumeBtn').style.display = paused ? 'inline-block' : 'none';
        document.getElementById('chooserStatus').textContent = paused ? 'Chooser is paused.' : 'Chooser is running.';
        if (!chooserScheduleLoaded) {
          document.getElementById('chooserStartAt').value = s.start_at || '';
          chooserScheduleLoaded = true;
        }
        var el = document.getElementById('chooserPhase');
        var st = s.stats;
        if (paused || !st) { el.textContent = ''; return; }
        var txt = (CHOOSER_PHASE_LABEL[st.phase] || st.phase || '');
        if (st.total) txt += ' · ' + (st.chosen || 0) + '/' + st.total + ' chosen';
        if (st.seconds_to_start != null && (st.phase === 'scheduled' || st.phase === 'prelogin')) txt += ' · starts in ' + fmtDuration(st.seconds_to_start);
        if (st.login_failures) txt += ' · login retries ' + st.login_failures;
        el.textContent = txt;
      });
    }
    function saveChooserSchedule() {
      var payload = {
        chooser_start_at: document.getElementById('chooserStartAt').value || '',
        chooser_prelogin_minutes: document.getElementById('chooserPrelogin').value || '3'
      };
      var status = document.getElementById('chooserScheduleStatus');
      status.textContent = 'Saving…';
      fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
        .then(function(r) { return r.json().then(function(d) { return r.ok ? d : Promise.reject(d); }); })
        .then(function() { status.textContent = 'Saved. Resume the chooser to arm it.'; setTimeout(function() { status.textContent = ''; }, 4000); })
        .catch(function(err) { status.textContent = (err && err.error) || 'Save failed'; });
    }
    function clearChooserStart() { document.getElementById('chooserStartAt').value = ''; }
    function discoveryPause() {
      fetch('/api/discovery/pause', { method: 'POST' }).then(function(r) { return r.json(); }).then(function() { loadDiscoveryStatus(); });
    }
    function discoveryResume() {
      fetch('/api/discovery/resume', { method: 'POST' }).then(function(r) { return r.json(); }).then(function() { loadDiscoveryStatus(); });
    }
    function discoveryReset() {
      if (!confirm('Reset discovery index? Scanning restarts from the start ID. Discovered courses are kept.')) return;
      fetch('/api/discovery/reset', { method: 'POST' }).then(function(r) { return r.json(); }).then(function() { loadDiscoveryStatus(); });
    }
    function loadDiscoveryStatus() {
      fetch('/api/discovery/status').then(function(r) { return r.json(); }).then(function(s) {
        var paused = s.paused;
        document.getElementById('discoveryPauseBtn').style.display = paused ? 'none' : 'inline-block';
        document.getElementById('discoveryResumeBtn').style.display = paused ? 'inline-block' : 'none';
        var text = paused ? 'Discovery is paused.' : 'Discovery is running.';
        if (s.last_processed_id >= s.start_id) {
          text += ' Last scanned ID ' + s.last_processed_id + ' (range ' + s.start_id + '–' + s.end_id + ').';
        } else {
          text += ' Starts from ID ' + s.start_id + ' (range ' + s.start_id + '–' + s.end_id + ').';
        }
        document.getElementById('discoveryStatus').textContent = text;
        var sp = s.speed;
        document.getElementById('discoverySpeed').textContent = paused ? '' : sp
          ? 'Speed ' + sp.ids_per_min + ' IDs/min · running ' + fmtDuration(sp.elapsed_seconds) + (sp.eta_seconds != null ? ' · ETA ' + fmtDuration(sp.eta_seconds) : '') + ' · ' + sp.workers + ' worker(s), ' + sp.delay_seconds + 's delay'
          : 'Speed: waiting for discovery to start scanning…';
      });
    }
    function fmtDuration(sec) {
      sec = Math.max(0, Math.round(sec));
      var h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), r = sec % 60;
      return h ? h + 'h ' + m + 'm' : m ? m + 'm ' + r + 's' : r + 's';
    }
    function loadCredentialsStatus() {
      fetch('/api/credentials/status').then(function(r) { return r.json(); }).then(function(s) {
        var el = document.getElementById('credentialsStatus');
        if (s.configured) {
          el.textContent = 'Configured: ' + s.email_preview;
          el.style.color = 'var(--success)';
        } else {
          el.textContent = 'Not configured. Enter credentials below.';
          el.style.color = 'var(--text-muted)';
        }
      });
    }
    function saveCredentials() {
      var email = (document.getElementById('credEmail').value || '').trim();
      var password = document.getElementById('credPassword').value || '';
      if (!email || !password) {
        document.getElementById('credentialsSaveStatus').textContent = 'Email and password required';
        document.getElementById('credentialsSaveStatus').style.color = 'var(--danger)';
        return;
      }
      document.getElementById('credentialsSaveStatus').textContent = 'Saving…';
      fetch('/api/credentials', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email, password: password })
      })
        .then(function(r) { return r.json().then(function(data) { return r.ok ? data : Promise.reject(data); }); })
        .then(function() {
          document.getElementById('credentialsSaveStatus').textContent = 'Saved (password encrypted)';
          document.getElementById('credentialsSaveStatus').style.color = 'var(--success)';
          document.getElementById('credPassword').value = '';
          loadCredentialsStatus();
          setTimeout(function() { document.getElementById('credentialsSaveStatus').textContent = ''; }, 3000);
        })
        .catch(function(err) {
          document.getElementById('credentialsSaveStatus').textContent = err.error || 'Save failed';
          document.getElementById('credentialsSaveStatus').style.color = 'var(--danger)';
        });
    }
    function loadSettings() {
      fetch('/api/settings').then(function(r) { return r.json(); }).then(function(s) {
        document.getElementById('settingChooserRetry').value = s.chooser_retry_seconds || '1';
        document.getElementById('chooserPrelogin').value = s.chooser_prelogin_minutes || '3';
        document.getElementById('settingDiscoveryStart').value = s.discovery_start_id || '1';
        document.getElementById('settingDiscoveryEnd').value = s.discovery_end_id || '800';
        document.getElementById('settingDiscoveryWorkers').value = s.discovery_workers || '4';
        document.getElementById('settingDiscoveryDelay').value = s.discovery_delay_seconds || '0.35';
        document.getElementById('settingSingleTab').checked = s.single_tab === '1' || s.single_tab === true;
        document.getElementById('settingHeadless').checked = s.headless === '1' || s.headless === true;
      });
    }
    function saveSettings() {
      var payload = {
        chooser_retry_seconds: document.getElementById('settingChooserRetry').value,
        discovery_start_id: document.getElementById('settingDiscoveryStart').value,
        discovery_end_id: document.getElementById('settingDiscoveryEnd').value,
        discovery_workers: document.getElementById('settingDiscoveryWorkers').value,
        discovery_delay_seconds: document.getElementById('settingDiscoveryDelay').value,
        single_tab: document.getElementById('settingSingleTab').checked ? '1' : '0',
        headless: document.getElementById('settingHeadless').checked ? '1' : '0'
      };
      document.getElementById('settingsStatus').textContent = 'Saving…';
      fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
        .then(function(r) { return r.json().then(function(data) { return r.ok ? data : Promise.reject(data); }); })
        .then(function() {
          document.getElementById('settingsStatus').textContent = 'Saved';
          setTimeout(function() { document.getElementById('settingsStatus').textContent = ''; }, 2000);
        })
        .catch(function(err) {
          document.getElementById('settingsStatus').textContent = err.error || 'Save failed';
        });
    }
    function matchActivityHeight() {
      var stack = document.getElementById('controlsStack');
      var panel = document.querySelector('.grid-2 > .panel.activity-panel');
      if (!stack || !panel || window.matchMedia('(max-width: 900px)').matches) {
        panel && (panel.style.height = '');
        return;
      }
      panel.style.height = stack.offsetHeight + 'px';
    }
    loadChooserStatus();
    loadDiscoveryStatus();
    loadCredentialsStatus();
    loadSettings();
    matchActivityHeight();
    window.addEventListener('resize', matchActivityHeight);
    setInterval(loadChooserStatus, 3000);
    setInterval(loadDiscoveryStatus, 3000);
    setInterval(matchActivityHeight, 1000);
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(INDEX_HTML)


@app.route("/favicon.ico")
def favicon():
    return "", 204


@app.route("/api/export/excel")
def api_export_excel():
    """Export courses, groups, activity log, notifications, and chooser targets to Excel."""
    try:
        buf = build_excel_export()
        filename = f"btu-autochooser-export-{datetime.utcnow().strftime('%Y%m%d-%H%M')}.xlsx"
        return Response(
            buf.read(),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/activities")
def api_activities():
    limit = request.args.get("limit", 100, type=int)
    return jsonify(get_activities(limit=limit))


@app.route("/api/schedule/find", methods=["POST"])
def api_schedule_find():
    """Match discovered groups against the user's free days/hours. Body: availability (day-index -> [[from,to]]),
    mode (all/any), query, sort, hide_conflicts."""
    data = request.get_json() or {}
    try:
        availability = parse_availability(data.get("availability"))
        result = find_courses(
            get_groups_with_schedule(),
            availability=availability,
            mode=data.get("mode", "all"),
            query=data.get("query", ""),
            sort=data.get("sort", "best"),
            targets=get_chooser_targets(),
            hide_conflicts=bool(data.get("hide_conflicts")),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    result["courses"] = result["courses"][:200]
    result["days"] = GEORGIAN_DAYS
    return jsonify(result)


@app.route("/api/courses")
def api_courses():
    search = request.args.get("search", "").strip() or None
    courses = get_courses(search=search)
    return jsonify(courses)


@app.route("/api/courses", methods=["DELETE"])
def api_courses_erase():
    deleted = delete_all_courses()
    log_activity("Courses erased", f"User erased {deleted} discovered course(s) from dashboard")
    return jsonify({"ok": True, "deleted": deleted})


@app.route("/api/courses/<int:course_id>")
def api_course_detail(course_id):
    c = get_course_with_groups(course_id)
    if not c:
        return jsonify({"error": "Not found"}), 404
    return jsonify(c)


@app.route("/api/sync", methods=["POST"])
def api_sync():
    global _discovery_process
    started, msg = start_background_sync()
    if not started:
        return jsonify({"message": msg, "error": None, "running": True})
    return jsonify({"message": msg, "error": None, "running": True})


@app.route("/api/sync/status")
def api_sync_status():
    global _discovery_process
    running = _discovery_process is not None and _discovery_process.poll() is None
    return jsonify({"running": running})


@app.route("/api/chooser/status")
def api_chooser_status():
    stats = get_chooser_stats()
    live = stats if stats and time.time() - stats.get("updated_at", 0) < 30 else None
    return jsonify({
        "paused": get_chooser_paused(),
        "start_at": get_chooser_start_at(),
        "stats": live,
    })


@app.route("/api/chooser/pause", methods=["POST"])
def api_chooser_pause():
    set_chooser_paused(True)
    log_activity("Chooser paused", "User paused from dashboard")
    return jsonify({"paused": True})


@app.route("/api/chooser/resume", methods=["POST"])
def api_chooser_resume():
    set_chooser_paused(False)
    log_activity("Chooser resumed", "User resumed from dashboard")
    return jsonify({"paused": False})


@app.route("/api/credentials/status")
def api_credentials_status():
    return jsonify(get_credentials_status())


@app.route("/api/credentials", methods=["POST"])
def api_credentials_post():
    data = request.get_json() or {}
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400
    try:
        set_credentials(email, password)
        log_activity("Credentials updated", "From dashboard")
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/discovery/status")
def api_discovery_status():
    last_id = get_last_processed_id(0)
    end_id = get_discovery_end_id()
    return jsonify({
        "paused": get_discovery_paused(),
        "last_processed_id": last_id,
        "start_id": get_discovery_start_id(),
        "end_id": end_id,
        "speed": _discovery_speed(last_id, end_id),
    })


def _discovery_speed(last_id, end_id):
    """Live discovery speed for the dashboard, or None if no pass has reported in the last 15 seconds."""
    stats = get_discovery_stats()
    now = time.time()
    if not stats or now - stats.get("updated_at", 0) > 15:
        return None
    ids_per_sec = (stats.get("ids_per_min") or 0) / 60
    return {
        "ids_per_min": round(stats.get("ids_per_min") or 0),
        "elapsed_seconds": int(now - stats.get("started_at", now)),
        "eta_seconds": int(max(0, end_id - last_id) / ids_per_sec) if ids_per_sec > 0 else None,
        "workers": stats.get("workers"),
        "delay_seconds": stats.get("delay_seconds"),
    }


@app.route("/api/discovery/pause", methods=["POST"])
def api_discovery_pause():
    set_discovery_paused(True)
    log_activity("Discovery paused", "User paused from dashboard")
    return jsonify({"paused": True})


@app.route("/api/discovery/resume", methods=["POST"])
def api_discovery_resume():
    set_discovery_paused(False)
    log_activity("Discovery resumed", "User resumed from dashboard")
    return jsonify({"paused": False})


@app.route("/api/discovery/reset", methods=["POST"])
def api_discovery_reset():
    start_id = request_discovery_reset()
    log_activity("Discovery reset", f"User reset discovery index; scanning restarts from ID {start_id}")
    return jsonify({"ok": True, "start_id": start_id})


@app.route("/api/settings")
def api_settings_get():
    return jsonify(get_settings_for_edit())


@app.route("/api/settings", methods=["POST"])
def api_settings_post():
    data = request.get_json() or {}
    try:
        retry = data.get("chooser_retry_seconds")
        if retry is not None:
            v = float(retry)
            if v < 0.3 or v > 10:
                return jsonify({"error": "chooser_retry_seconds must be between 0.3 and 10"}), 400
        start_at = data.get("chooser_start_at")
        if start_at:
            from datetime import datetime as _dt
            try:
                _dt.fromisoformat(str(start_at))
            except ValueError:
                return jsonify({"error": "Invalid start time"}), 400
        prelogin = data.get("chooser_prelogin_minutes")
        if prelogin is not None and str(prelogin) != "":
            v = float(prelogin)
            if v < 0 or v > 120:
                return jsonify({"error": "chooser_prelogin_minutes must be between 0 and 120"}), 400
        start_id = data.get("discovery_start_id")
        if start_id is not None:
            int(start_id)
        end_id = data.get("discovery_end_id")
        if end_id is not None:
            int(end_id)
        workers = data.get("discovery_workers")
        if workers is not None:
            v = int(workers)
            if v < 1 or v > 8:
                return jsonify({"error": "discovery_workers must be between 1 and 8"}), 400
        delay = data.get("discovery_delay_seconds")
        if delay is not None:
            v = float(delay)
            if v < 0.1 or v > 10:
                return jsonify({"error": "discovery_delay_seconds must be between 0.1 and 10"}), 400
        set_settings_from_dict(data)
        return jsonify({"ok": True})
    except (ValueError, TypeError) as e:
        return jsonify({"error": "Invalid value: " + str(e)}), 400


@app.route("/api/notifications")
def api_notifications():
    since_id = request.args.get("since_id", 0, type=int)
    limit = request.args.get("limit", 50, type=int)
    change_type = request.args.get("type", "").strip() or None
    if change_type and change_type not in ("new", "updated", "chooser_success"):
        change_type = None
    return jsonify(get_notifications(since_id=since_id, limit=limit, change_type=change_type))


@app.route("/api/targets")
def api_targets():
    return jsonify(get_chooser_targets_enriched())


@app.route("/api/targets", methods=["POST"])
def api_targets_add():
    data = request.get_json() or {}
    url = (data.get("course_url") or "").strip()
    group = str(data.get("group_number") or "").strip()
    if not url or not group:
        return jsonify({"error": "course_url and group_number required"}), 400
    try:
        tid = add_chooser_target(url, group)
        return jsonify({"id": tid})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/targets/<int:target_id>", methods=["DELETE"])
def api_targets_delete(target_id):
    try:
        delete_chooser_target(target_id)
        return jsonify({"ok": True})
    except Exception:
        return jsonify({"error": "Not found"}), 404


@app.route("/api/notifications/stream")
def api_notifications_stream():
    """Server-Sent Events: push new notifications to connected dashboard clients."""
    def gen():
        last_id = 0
        while True:
            try:
                notifications = get_notifications(since_id=last_id, limit=20)
                if notifications:
                    for n in notifications:
                        if n["id"] > last_id:
                            last_id = n["id"]
                    yield f"data: {json.dumps(notifications)}\n\n"
                else:
                    yield "data: []\n\n"
            except Exception:
                yield "data: []\n\n"
            import time
            time.sleep(2)
    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _prune_loop(interval_seconds=3600, keep_days=7):
    """Background: prune old activity_log and notifications every interval_seconds to limit RAM/disk."""
    while True:
        time.sleep(interval_seconds)
        try:
            prune_old_activity_log(keep_days)
            prune_old_notifications(keep_days)
        except Exception:
            pass


def setup_dashboard():
    """Run once before serving: prune old data and start periodic prune daemon (reduces long-run RAM use)."""
    try:
        prune_old_activity_log(7)
        prune_old_notifications(7)
    except Exception:
        pass
    daemon = threading.Thread(target=_prune_loop, kwargs={"interval_seconds": 3600, "keep_days": 7}, daemon=True)
    daemon.start()


if __name__ == "__main__":
    init_db()
    setup_dashboard()
    start_background_sync()
    # Default 5001: macOS often uses 5000 for AirPlay Receiver
    port = int(os.environ.get("PORT", "5001"))
    print(f"Dashboard: http://127.0.0.1:{port}")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
