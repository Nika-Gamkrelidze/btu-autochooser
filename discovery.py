"""
Background discovery: crawl course IDs from DISCOVERY_START_ID to DISCOVERY_END_ID in a loop.
Tracks progress in DB (last_processed_id). New courses → insert + notify. Existing courses →
compare groups; if changed, update DB + add notification (before/after). Runs until killed.
"""
import gc
import re
import time

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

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
)
from main import create_driver, wait_for_google_login, groups_tab_url, START_URL
from selenium.webdriver.support.ui import WebDriverWait

BASE_COURSE_URL = "https://classroom.btu.edu.ge/ge/student/me/course/index"
# Discovery range: read from DB (get_discovery_start_id, get_discovery_end_id) each lap; .env fallback.

# Check discovery_paused every N course IDs so pause takes effect during a lap
DISCOVERY_PAUSE_CHECK_INTERVAL = 20
# Run GC every N courses to limit long-run memory growth
DISCOVERY_GC_INTERVAL = 150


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


def run_discovery_once(driver, wait, start_id: int, end_id: int, own_driver: bool) -> int:
    """One pass from start_id to end_id. Updates last_processed_id and notifications. Returns count of new+updated."""
    found = 0
    for idx, cid in enumerate(range(start_id, end_id + 1)):
        if idx > 0 and idx % DISCOVERY_PAUSE_CHECK_INTERVAL == 0 and get_discovery_paused():
            return found
        # Reset from dashboard: stop the lap so the caller rewinds, instead of overwriting last_processed_id
        if is_discovery_reset_requested():
            return found
        url = f"{BASE_COURSE_URL}/{cid}"
        try:
            if own_driver:
                driver.get(url)
                time.sleep(0.35)
            page_source = driver.page_source
            # Groups are on a separate tab now; the stored course URL stays course/index/<id>
            tab_url = groups_tab_url(page_source, url) if own_driver and 'id="groups"' not in page_source else None
            if tab_url:
                driver.get(tab_url)
                time.sleep(0.35)
                page_source = driver.page_source
        except Exception as e:
            log_activity("Discovery error", f"{url}: {e}")
            set_last_processed_id(cid)
            continue
        if not is_non_empty_page(page_source):
            set_last_processed_id(cid)
            del page_source
            continue
        try:
            course_name, semester_text, course_code, groups_list = parse_course_page(url, page_source)
        except Exception as e:
            log_activity("Discovery parse error", f"{url}: {e}")
            set_last_processed_id(cid)
            del page_source
            continue
        del page_source
        if idx > 0 and idx % DISCOVERY_GC_INTERVAL == 0:
            gc.collect()
        try:
            existing_id = get_course_id_by_url(url)
            if existing_id is None:
                course_id = upsert_course(url, name=course_name, semester_text=semester_text, course_code=course_code)
                delete_groups_for_course(course_id)
                for g in groups_list:
                    extra = {"schedule": g.get("schedule")} if g.get("schedule") else None
                    upsert_group(course_id, group_number=g["group_number"], lecturer_name=g.get("lecturer_name") or "", capacity=g.get("capacity"), extra=extra)
                add_notification(course_id, url, course_name, "new", before_json=None, after_json=groups_list, message=f"New course: {course_name or url}")
                found += 1
                log_activity("Discovered new course", f"{course_name or url} ({len(groups_list)} groups)")
            else:
                old_groups = get_course_groups_snapshot(existing_id)
                if not groups_equal(old_groups, groups_list):
                    upsert_course(url, name=course_name, semester_text=semester_text, course_code=course_code)
                    course_id = get_course_id_by_url(url)
                    delete_groups_for_course(course_id)
                    for g in groups_list:
                        extra = {"schedule": g.get("schedule")} if g.get("schedule") else None
                        upsert_group(course_id, group_number=g["group_number"], lecturer_name=g.get("lecturer_name") or "", capacity=g.get("capacity"), extra=extra)
                    add_notification(course_id, url, course_name, "updated", before_json=old_groups, after_json=groups_list, message=f"Groups changed: {course_name or url}")
                    found += 1
                    log_activity("Course updated", f"{course_name or url} — groups changed")
            set_last_processed_id(cid)
        except Exception as e:
            log_activity("Discovery save error", f"{url}: {e}")
            set_last_processed_id(cid)
    return found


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
                log_activity("Discovery started", f"Scanning IDs {start_id}–{end_id} ({total} pages).")
            found = run_discovery_once(driver, wait, start_id, end_id, own_driver=True)
            log_activity("Discovery lap done", f"Lap {lap}: {found} new/updated courses (IDs {start_id}–{end_id}).")
            time.sleep(2)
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
        wait = WebDriverWait(driver, timeout=10)
        driver.get(START_URL)
        time.sleep(2)
        wait_for_google_login(driver, wait, max_wait_2fa_seconds=120)
    total = end_id - start_id + 1
    log_activity("Discovery started", f"Scanning course IDs {start_id}–{end_id} ({total} pages).")
    found = run_discovery_once(driver, wait, start_id, end_id, own_driver=own_driver)
    log_activity("Discovery finished", f"Found {found} new/updated courses (IDs {start_id}–{end_id})")
    if own_driver:
        driver.quit()
    return found
