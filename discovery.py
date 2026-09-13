"""
Background discovery: crawl course IDs from DISCOVERY_START_ID to DISCOVERY_END_ID in a loop.
Selenium signs in once; parallel HTTP workers fetch course pages with the browser's cookies.
Tracks progress in DB (last_processed_id). New courses → insert + notify. Existing courses →
compare groups; if changed, update DB + add notification (before/after). Runs until killed.
"""
import gc
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import requests
from bs4 import BeautifulSoup

from db import (
    init_db,
    log_activity,
    upsert_course,
    upsert_group,
    delete_groups_for_course,
    get_course_id_by_url,
    get_last_processed_id,
    set_last_processed_id,
    get_course_groups_snapshot,
    groups_equal,
    add_notification,
    get_discovery_paused,
    get_discovery_start_id,
    get_discovery_end_id,
    is_discovery_reset_requested,
    consume_discovery_reset_request,
    get_discovery_workers,
    get_discovery_delay_seconds,
    set_discovery_stats,
)
from main import create_driver, wait_for_google_login, groups_tab_url, START_URL
from selenium.webdriver.support.ui import WebDriverWait

BASE_COURSE_URL = "https://classroom.btu.edu.ge/ge/student/me/course/index"
# Discovery range: read from DB (get_discovery_start_id, get_discovery_end_id) each lap; .env fallback.

# Check discovery_paused every N course IDs so pause takes effect during a lap
DISCOVERY_PAUSE_CHECK_INTERVAL = 20
# Run GC every N courses to limit long-run memory growth
DISCOVERY_GC_INTERVAL = 150
# A real course page's final URL; nonexistent IDs redirect to the course list, signed-out requests to /login
COURSE_PAGE_RE = re.compile(r"/course/(?:index|groups)/\d+")
# Wait before trying again when the browser session couldn't be restored
SIGNED_OUT_RETRY_SECONDS = 300


def wait_until_discovery_resumed():
    """Block until discovery is resumed from the dashboard (discovery_paused in DB)."""
    while get_discovery_paused():
        time.sleep(1.5)


def is_non_empty_page(page_source: str) -> bool:
    if not page_source or len(page_source) < 500:
        return False
    if "Main = {" not in page_source:
        return False
    if 'id="groups"' not in page_source and "navbar" not in page_source and "legend" not in page_source:
        return False
    return True


def parse_course_page(url: str, page_source: str) -> tuple:
    soup = BeautifulSoup(page_source, "html.parser")
    course_name = ""
    semester_text = ""
    course_code = ""
    legend = soup.find("legend")
    if legend:
        course_name = (legend.get_text() or "").strip()
        if " - " in course_name:
            course_code, _ = course_name.split(" - ", 1)
            course_code = course_code.strip()
    pre_tag = soup.find("div", class_="custom_pre_tag")
    if pre_tag:
        semester_text = (pre_tag.get_text() or "").strip()
    groups_list = []
    table = soup.find("table", id="groups")
    if not table:
        return course_name, semester_text, course_code, groups_list
    tbody = table.find("tbody")
    if not tbody:
        return course_name, semester_text, course_code, groups_list
    for tr in tbody.find_all("tr"):
        group_title = tr.find("a", class_="group_title")
        if not group_title:
            continue
        raw = (group_title.get_text() or "").strip()
        match = re.search(r"ჯგუფი\s+([\d.]+)\s*[-–]?\s*\((\d+)\)?", raw)
        group_number = match.group(1) if match else raw.replace("ჯგუფი", "").strip() or "?"
        capacity = int(match.group(2)) if match and match.lastindex >= 2 else None
        lecturer_name = ""
        td = group_title.find_parent("td")
        if td:
            lector_link = td.find("a", href=re.compile(r"lector/"))
            if lector_link:
                lecturer_name = (lector_link.get_text() or "").strip()
            else:
                full_td = (td.get_text() or "").strip()
                group_part = (group_title.get_text() or "").strip()
                rest = full_td.replace(group_part, "", 1).strip()
                if rest and "არჩევა" not in rest:
                    lecturer_name = rest
        schedule = []
        next_tr = tr.find_next_sibling("tr")
        if next_tr:
            inner_table = next_tr.find("table")
            if inner_table:
                inner_tbody = inner_table.find("tbody")
                if inner_tbody:
                    for row in inner_tbody.find_all("tr"):
                        cells = row.find_all("td")
                        if len(cells) >= 3:
                            day = (cells[0].get_text() or "").strip()
                            time_slot = (cells[1].get_text() or "").strip()
                            room = (cells[2].get_text() or "").strip()
                            if day or time_slot or room:
                                schedule.append({"day": day, "time": time_slot, "room": room})
        groups_list.append({
            "group_number": group_number,
            "lecturer_name": lecturer_name or "",
            "capacity": capacity,
            "schedule": schedule,
        })
    return course_name, semester_text, course_code, groups_list


class SessionExpired(Exception):
    """A request landed on the login page or was blocked (Cloudflare challenge / rate limit)."""

    def __init__(self, generation):
        super().__init__(f"browser session #{generation} no longer works")
        self.generation = generation


class CourseFetcher:
    """Fetches course pages over plain HTTP from worker threads, using the logged-in browser's cookies.
    refresh() drives Selenium, so only the thread that owns the driver may call it."""

    def __init__(self, driver, wait):
        self.driver = driver
        self.wait = wait
        self.delay = get_discovery_delay_seconds()
        self.generation = 0
        self._lock = threading.Lock()
        self._local = threading.local()
        self._copy_browser_session()

    def _copy_browser_session(self):
        user_agent = self.driver.execute_script("return navigator.userAgent")
        cookies = self.driver.get_cookies()
        with self._lock:
            self.user_agent, self.cookies = user_agent, cookies
            self.generation += 1

    def refresh(self):
        """Sign in again in the browser if needed, then copy its fresh cookies."""
        self.driver.get(START_URL)
        time.sleep(2)
        wait_for_google_login(self.driver, self.wait, max_wait_2fa_seconds=120)
        self._copy_browser_session()

    def _session(self):
        local = self._local
        if getattr(local, "generation", None) != self.generation:
            with self._lock:
                session = requests.Session()
                session.headers["User-Agent"] = self.user_agent
                for c in self.cookies:
                    session.cookies.set(c["name"], c["value"], domain=c.get("domain"), path=c.get("path", "/"))
                local.session, local.generation = session, self.generation
        return local.session

    def _get(self, session, url, generation):
        r = session.get(url, timeout=20)
        if "/login" in r.url or r.status_code in (403, 429, 503):
            raise SessionExpired(generation)
        r.raise_for_status()
        return r.text if COURSE_PAGE_RE.search(r.url) else ""

    def fetch(self, cid):
        """Worker thread: fetch course/index/<id> and its groups tab, then parse.
        Returns (url, parsed); parsed is None when the ID has no course page."""
        generation = self.generation
        session = self._session()
        url = f"{BASE_COURSE_URL}/{cid}"
        try:
            page_source = self._get(session, url, generation)
            # Groups are on a separate tab; the stored course URL stays course/index/<id>
            tab_url = groups_tab_url(page_source, url) if page_source and 'id="groups"' not in page_source else None
            if tab_url:
                time.sleep(self.delay)
                page_source = self._get(session, tab_url, generation)
        finally:
            time.sleep(self.delay)
        if not is_non_empty_page(page_source):
            return url, None
        return url, parse_course_page(url, page_source)


class SpeedMeter:
    """Rolling IDs/min over the last minute, saved to the DB every 2 seconds for the dashboard."""

    def __init__(self, start_id, end_id, workers, fetcher):
        self.start_id = start_id
        self.end_id = end_id
        self.workers = workers
        self.fetcher = fetcher
        self.started_at = time.time()
        self.recent = deque()
        self.saved_at = 0.0

    def tick(self, cid):
        now = time.time()
        self.recent.append(now)
        while now - self.recent[0] > 60:
            self.recent.popleft()
        if now - self.saved_at < 2 and cid < self.end_id:
            return
        self.saved_at = now
        window = max(1.0, min(60.0, now - self.started_at))
        set_discovery_stats({
            "started_at": self.started_at,
            "updated_at": now,
            "start_id": self.start_id,
            "end_id": self.end_id,
            "current_id": cid,
            "ids_per_min": round(len(self.recent) * 60 / window, 1),
            "workers": self.workers,
            "delay_seconds": self.fetcher.delay,
        })


def save_course(url, parsed) -> int:
    """Insert a new course, or replace its groups if they changed (with a notification). Returns 1 if new or changed."""
    course_name, semester_text, course_code, groups_list = parsed
    existing_id = get_course_id_by_url(url)
    if existing_id is None:
        course_id = upsert_course(url, name=course_name, semester_text=semester_text, course_code=course_code)
        delete_groups_for_course(course_id)
        for g in groups_list:
            extra = {"schedule": g.get("schedule")} if g.get("schedule") else None
            upsert_group(course_id, group_number=g["group_number"], lecturer_name=g.get("lecturer_name") or "", capacity=g.get("capacity"), extra=extra)
        add_notification(course_id, url, course_name, "new", before_json=None, after_json=groups_list, message=f"New course: {course_name or url}")
        log_activity("Discovered new course", f"{course_name or url} ({len(groups_list)} groups)")
        return 1
    old_groups = get_course_groups_snapshot(existing_id)
    if groups_equal(old_groups, groups_list):
        return 0
    upsert_course(url, name=course_name, semester_text=semester_text, course_code=course_code)
    delete_groups_for_course(existing_id)
    for g in groups_list:
        extra = {"schedule": g.get("schedule")} if g.get("schedule") else None
        upsert_group(existing_id, group_number=g["group_number"], lecturer_name=g.get("lecturer_name") or "", capacity=g.get("capacity"), extra=extra)
    add_notification(existing_id, url, course_name, "updated", before_json=old_groups, after_json=groups_list, message=f"Groups changed: {course_name or url}")
    log_activity("Course updated", f"{course_name or url} — groups changed")
    return 1


def run_discovery_once(driver, wait, start_id: int, end_id: int):
    """One pass from start_id to end_id with parallel HTTP workers. Pages are saved in ID order, so
    last_processed_id never passes an unfinished ID. Returns (found, outcome); outcome is "done",
    "paused", "reset", "workers" (worker count changed) or "signed_out"."""
    workers = get_discovery_workers()
    fetcher = CourseFetcher(driver, wait)
    meter = SpeedMeter(start_id, end_id, workers, fetcher)
    found = 0
    outcome = "done"
    pending = deque()  # (cid, future), oldest first
    next_cid = start_id
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="discovery")
    try:
        while True:
            # Keep two requests per worker queued; check dashboard controls every N IDs
            while outcome == "done" and next_cid <= end_id and len(pending) < workers * 2:
                if next_cid > start_id and (next_cid - start_id) % DISCOVERY_PAUSE_CHECK_INTERVAL == 0:
                    if get_discovery_paused():
                        outcome = "paused"
                        break
                    if get_discovery_workers() != workers:
                        outcome = "workers"
                        break
                    fetcher.delay = get_discovery_delay_seconds()
                pending.append((next_cid, pool.submit(fetcher.fetch, next_cid)))
                next_cid += 1
            if not pending:
                break
            # Reset from dashboard: drop queued pages so nothing overwrites the rewound last_processed_id
            if is_discovery_reset_requested():
                outcome = "reset"
                break
            cid, future = pending.popleft()
            try:
                try:
                    url, parsed = future.result()
                except SessionExpired as e:
                    if e.generation == fetcher.generation:
                        log_activity("Discovery signed out", "Refreshing the browser session")
                        fetcher.refresh()
                    url, parsed = fetcher.fetch(cid)
            except SessionExpired:
                log_activity("Discovery signed out", f"Could not restore the session; retrying in {SIGNED_OUT_RETRY_SECONDS // 60} min")
                outcome = "signed_out"
                break
            except Exception as e:
                log_activity("Discovery error", f"{BASE_COURSE_URL}/{cid}: {e}")
                url, parsed = None, None
            if parsed is not None:
                try:
                    found += save_course(url, parsed)
                except Exception as e:
                    log_activity("Discovery save error", f"{url}: {e}")
            set_last_processed_id(cid)
            meter.tick(cid)
            if cid % DISCOVERY_GC_INTERVAL == 0:
                gc.collect()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return found, outcome


def run_discovery_loop():
    """Infinite background loop: START→END, then restart from START. Tracks progress in DB. Runs in subprocess."""
    init_db()
    driver = create_driver()
    wait = WebDriverWait(driver, timeout=10)
    driver.get(START_URL)
    time.sleep(2)
    wait_for_google_login(driver, wait, max_wait_2fa_seconds=120)
    discovery_start = get_discovery_start_id()
    discovery_end = get_discovery_end_id()
    log_activity("Discovery loop started", f"Background sync {discovery_start}–{discovery_end}. Loops until stopped.")
    lap = 0
    try:
        while True:
            wait_until_discovery_resumed()
            discovery_start = get_discovery_start_id()
            discovery_end = get_discovery_end_id()
            lap += 1
            if consume_discovery_reset_request():
                set_last_processed_id(discovery_start - 1)
                log_activity("Discovery reset", f"Restarting from ID {discovery_start}")
            last = get_last_processed_id(0)
            next_id = last + 1
            if next_id > discovery_end:
                set_last_processed_id(discovery_start - 1)
                next_id = discovery_start
                log_activity("Discovery loop", f"Lap {lap}: restarting from ID {discovery_start}")
            start_id = next_id
            end_id = discovery_end
            total = end_id - start_id + 1
            if lap == 1:
                log_activity("Discovery started", f"Scanning IDs {start_id}–{end_id} ({total} pages) with {get_discovery_workers()} worker(s).")
            found, outcome = run_discovery_once(driver, wait, start_id, end_id)
            if outcome == "done":
                log_activity("Discovery lap done", f"Lap {lap}: {found} new/updated courses (IDs {start_id}–{end_id}).")
            elif outcome == "workers":
                log_activity("Discovery workers changed", f"Continuing from ID {get_last_processed_id(0) + 1} with {get_discovery_workers()} worker(s).")
            time.sleep(SIGNED_OUT_RETRY_SECONDS if outcome == "signed_out" else 2)
    finally:
        driver.quit()
        log_activity("Discovery loop stopped", "Background sync ended.")


def run_discovery(driver=None, wait=None, start_id: int = None, end_id: int = None):
    """Single pass (for backward compatibility). If no driver, creates one and runs one pass then exits."""
    init_db()
    discovery_start = get_discovery_start_id()
    discovery_end = get_discovery_end_id()
    if consume_discovery_reset_request():
        set_last_processed_id(discovery_start - 1)
    start_id = start_id if start_id is not None else get_last_processed_id(0) + 1
    if start_id > discovery_end:
        set_last_processed_id(discovery_start - 1)
        start_id = discovery_start
    end_id = end_id if end_id is not None else discovery_end
    own_driver = driver is None
    if own_driver:
        driver = create_driver()
    wait = wait or WebDriverWait(driver, timeout=10)
    if own_driver:
        driver.get(START_URL)
        time.sleep(2)
        wait_for_google_login(driver, wait, max_wait_2fa_seconds=120)
    total = end_id - start_id + 1
    log_activity("Discovery started", f"Scanning course IDs {start_id}–{end_id} ({total} pages).")
    found, _ = run_discovery_once(driver, wait, start_id, end_id)
    log_activity("Discovery finished", f"Found {found} new/updated courses (IDs {start_id}–{end_id})")
    if own_driver:
        driver.quit()
    return found
