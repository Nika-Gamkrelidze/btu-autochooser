"""
BTU Auto-chooser — runs in a real browser via Selenium and auto-clicks
the login button, one of the action buttons, and the bookmark.
Uses Google sign-in for classroom.btu.edu.ge.
"""

import os
import re
import subprocess
import threading
import time
from random import random
from urllib.parse import urljoin

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
def _get_gmail_credentials():
    """Return (email, password) from DB (encrypted) or env. DB takes precedence."""
    try:
        from db import get_credentials
        email, pwd = get_credentials()
        if email and pwd:
            return email, pwd
    except ImportError:
        pass
    return (
        os.environ.get("GMAIL_USER", "").strip(),
        os.environ.get("GMAIL_PASSWORD", "").strip(),
    )


import chooser_engine

try:
    from db import (
        log_activity,
        get_chooser_paused,
        get_chooser_targets,
        add_notification,
        get_course_name_by_url,
        get_chooser_retry_seconds,
        get_headless,
        get_single_tab,
        get_chooser_start_at,
        get_chooser_prelogin_minutes,
        set_chooser_stats,
    )
except ImportError:
    def log_activity(msg, detail=None):
        pass
    def get_chooser_paused():
        return False
    def get_chooser_targets():
        return []
    def add_notification(*args, **kwargs):
        pass
    def get_course_name_by_url(url):
        return None
    def get_chooser_retry_seconds():
        try:
            return max(0.3, min(10.0, float(os.environ.get("CHOOSER_RETRY_SECONDS", "1.0").strip())))
        except (ValueError, TypeError):
            return 1.0
    def get_headless():
        return os.environ.get("HEADLESS", "").strip().lower() in ("1", "true", "yes")
    def get_single_tab():
        return os.environ.get("SINGLE_TAB", "").strip().lower() in ("1", "true", "yes")
    def get_chooser_start_at():
        return os.environ.get("CHOOSER_START_AT", "").strip()
    def get_chooser_prelogin_minutes():
        try:
            return max(0.0, float(os.environ.get("CHOOSER_PRELOGIN_MINUTES", "3").strip()))
        except (ValueError, TypeError):
            return 3.0
    def set_chooser_stats(stats):
        pass

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

# --- Configuration ---
START_URL = "https://classroom.btu.edu.ge"

# Google login: credentials from DB (dashboard) or env fallback. Password stored encrypted in DB.

# Optional: use a Chrome profile where you're already logged into Google.
# Leave empty to use a fresh profile (then we use GMAIL_* env to log in).
# Example (macOS): os.path.expanduser("~/Library/Application Support/Google/Chrome")
CHROME_USER_DATA_DIR = os.environ.get("CHROME_USER_DATA_DIR", "").strip()

# Course(s) and group(s): loaded from dashboard-defined targets (chooser_targets table). Define from dashboard.
def _load_course_list():
    """Load (url, group_number) list from DB (chooser_targets). Refreshed each cycle."""
    targets = get_chooser_targets()
    return [(t["course_url"], t["group_number"]) for t in targets]


def _notify_chooser_success(url: str, group: str, already: bool = False):
    """Record a chooser_success notification when auto-chooser selects a group."""
    try:
        name = get_course_name_by_url(url) or url
        msg = f"Already in group {group}: {name}" if already else f"Chosen: {name} (group {group})"
        add_notification(
            course_id=None,
            course_url=url,
            course_name=name,
            change_type="chooser_success",
            message=msg,
        )
    except Exception:
        pass

# CSS selectors for the elements to click (customize for your site)
LOGIN_SELECTOR = "button[type='submit'], .btn-login, #login-btn"  # Login button
BOOKMARK_SELECTOR = ".bookmark, [data-bookmark], #bookmark"       # Bookmark / fav link
BUTTONS_SELECTOR = ".action-buttons button, .btn-group .btn"     # Selector that matches all 7 buttons
ACTIVE_BUTTON_CLASS = "btn-primary"  # Class that marks the “active” button to click (optional)

# How long to run the loop (seconds). None = run until you close the browser.
RUN_DURATION_SECONDS = None

# HEADLESS, SINGLE_TAB, CHOOSER_RETRY_SECONDS: read from dashboard DB (get_headless, get_single_tab, get_chooser_retry_seconds) with .env fallback.


def _clear_chromedriver_quarantine(path):
    """On macOS, remove quarantine so chromedriver can be executed (avoids 'Can not connect to the Service')."""
    if not path or not os.path.exists(path):
        return
    try:
        subprocess.run(["xattr", "-cr", path], capture_output=True, timeout=5)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass


def _clear_chromedriver_cache_and_redownload():
    """Remove cached chromedriver so the next install() fetches a fresh binary (can fix corrupted/quarantined cache)."""
    import shutil
    wdm = os.path.expanduser("~/.wdm/drivers/chromedriver")
    if os.path.exists(wdm):
        try:
            shutil.rmtree(wdm)
        except Exception:
            pass


def get_chrome_profile_dir():
    """Persistent Chrome profile for the chooser, so Google stays signed in across restarts and a
    registration-day kick only needs a quick 'Sign in with Google' redirect (far fewer Google requests).
    Lives next to the DB; discovery uses its own fresh driver so the two never share a profile."""
    from db import DB_PATH
    return os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "chrome-profile")


def create_driver(user_data_dir=None):
    options = Options()
    if get_headless():
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    # Reduce memory use for long-running sessions
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-software-rasterizer")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-background-networking")
    options.add_argument("--no-first-run")
    options.add_argument("--disable-default-apps")
    options.add_argument("--disable-sync")
    options.add_argument("--metrics-recording-only")
    options.add_argument("--mute-audio")
    # Reduce "Sign in to Chrome?" prompt (sync/profile sign-in)
    options.add_experimental_option("prefs", {
        "signin.allowed_on_next_startup": False,
        "credentials_enable_service": False,
        "profile.password_manager_enabled": False,
    })
    profile = user_data_dir or CHROME_USER_DATA_DIR
    if profile:
        options.add_argument(f"--user-data-dir={profile}")
        options.add_argument("--profile-directory=Default")
    # Docker/Chromium: use system binary when CHROME_BIN and CHROMEDRIVER_PATH are set
    chrome_bin = os.environ.get("CHROME_BIN", "").strip()
    chromedriver_path = os.environ.get("CHROMEDRIVER_PATH", "").strip()
    if chrome_bin:
        options.binary_location = chrome_bin
    if chromedriver_path:
        return webdriver.Chrome(service=Service(chromedriver_path), options=options)
    driver_path = ChromeDriverManager().install()
    _clear_chromedriver_quarantine(driver_path)
    try:
        return webdriver.Chrome(service=Service(driver_path), options=options)
    except WebDriverException as e:
        err = str(e)
        if "Can not connect to the Service" not in err:
            raise
        print("Chromedriver failed to start (often macOS quarantine). Clearing quarantine and retrying...")
        _clear_chromedriver_quarantine(os.path.dirname(driver_path))
        wdm_cache = os.path.expanduser("~/.wdm/drivers/chromedriver")
        if os.path.exists(wdm_cache):
            _clear_chromedriver_quarantine(wdm_cache)
        try:
            return webdriver.Chrome(service=Service(driver_path), options=options)
        except WebDriverException:
            pass
        print("Retry failed. Clearing chromedriver cache and re-downloading...")
        _clear_chromedriver_cache_and_redownload()
        driver_path = ChromeDriverManager().install()
        _clear_chromedriver_quarantine(driver_path)
        try:
            return webdriver.Chrome(service=Service(driver_path), options=options)
        except WebDriverException:
            print(
                "Chromedriver still failing. Run in Terminal:  xattr -cr ~/.wdm/drivers/chromedriver\n"
                "If a security dialog appeared, click Allow. Then restart this app."
            )
            raise


def wait_for_google_login(driver, wait, max_wait_2fa_seconds=None):
    """Handle Google sign-in: click 'Sign in with Google' on BTU, then fill email/password on accounts.google.com.
    If max_wait_2fa_seconds is set (e.g. 120), stop waiting for 2FA after that many seconds so the caller doesn't hang."""
    # Wait for and click "Sign in with Google" (or similar) on the BTU page
    try:
        google_btn = wait.until(
            EC.element_to_be_clickable((
                By.XPATH,
                "//a[contains(@href,'accounts.google.com') or contains(.,'Google')] | //button[contains(.,'Google')]"
            ))
        )
        google_btn.click()
        print("Clicked Sign in with Google")
        time.sleep(2)
    except Exception:
        # Maybe already on Google or page structure is different
        pass

    # If we're on accounts.google.com and have credentials, fill the form
    if "accounts.google.com" in driver.current_url:
        gmail_user, gmail_password = _get_gmail_credentials()
        if not (gmail_user and gmail_password):
            print("No credentials set. Configure in Dashboard (Settings → Google credentials) or set GMAIL_USER/GMAIL_PASSWORD. Log in manually in the browser.")
        else:
            try:
                # Email step
                email_inp = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "input[type='email'], input[name='identifier']")))
                email_inp.clear()
                email_inp.send_keys(gmail_user)
                email_inp.send_keys(Keys.RETURN)
                time.sleep(2)
                # Password step
                pwd_inp = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "input[type='password'], input[name='Passwd']")))
                pwd_inp.clear()
                pwd_inp.send_keys(gmail_password)
                pwd_inp.send_keys(Keys.RETURN)
                time.sleep(2)
                print("Submitted Google email and password")
            except Exception as e:
                print("Could not auto-fill Google form:", e)

    # If you use 2FA: complete it in the browser, then we continue.
    waited = 0
    while "accounts.google.com" in driver.current_url:
        if max_wait_2fa_seconds is not None and waited >= max_wait_2fa_seconds:
            print("Login wait timeout; continuing anyway.")
            break
        print("Complete sign-in in the browser (e.g. 2FA). Waiting 60s...")
        chunk = 60
        if max_wait_2fa_seconds is not None:
            chunk = min(60, max_wait_2fa_seconds - waited)
            if chunk <= 0:
                break
        time.sleep(chunk)
        waited += chunk
        if "classroom.btu.edu.ge" in driver.current_url or "myaccount.google.com" in driver.current_url:
            break

    # Return to classroom if we were redirected away
    if "classroom.btu.edu.ge" not in driver.current_url:
        driver.get(START_URL)
        time.sleep(2)


def _try_click_use_chrome_without_account(driver):
    """Try to find and click 'Use Chrome Without an Account'. Returns True if clicked."""
    selectors = [
        "//button[contains(., 'Use Chrome Without an Account')]",
        "//*[@role='button' and contains(., 'Use Chrome Without an Account')]",
        "//*[contains(text(), 'Use Chrome Without an Account')]",
        "//span[contains(text(), 'Use Chrome Without an Account')]/ancestor::*[@role='button' or self::button][1]",
    ]
    for xpath in selectors:
        try:
            el = driver.find_element(By.XPATH, xpath)
            if el.is_displayed():
                el.click()
                return True
        except Exception:
            continue
    return False


def dismiss_sign_in_to_chrome_prompt(driver):
    """Click 'Use Chrome Without an Account' when Chrome shows 'Sign in to Chrome?'."""
    try:
        if _try_click_use_chrome_without_account(driver):
            print("Dismissed 'Sign in to Chrome?' (Use Chrome Without an Account)")
            time.sleep(0.5)
            return True
        # Dialog might be inside an iframe
        for frame in driver.find_elements(By.TAG_NAME, "iframe"):
            try:
                driver.switch_to.frame(frame)
                if _try_click_use_chrome_without_account(driver):
                    print("Dismissed 'Sign in to Chrome?' (inside iframe)")
                    time.sleep(0.5)
                    driver.switch_to.default_content()
                    return True
            except Exception:
                pass
            finally:
                driver.switch_to.default_content()
    except Exception:
        pass
    return False


def wait_for_and_dismiss_sign_in_prompt(driver, wait_seconds=25):
    """Poll for the 'Sign in to Chrome?' dialog (it can appear after a delay) and dismiss it."""
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if dismiss_sign_in_to_chrome_prompt(driver):
            return
        time.sleep(1.5)


def _group_row_matches(group_number, link_text):
    """True if link text (e.g. 'ჯგუფი 1.1 - (27)') corresponds to the requested group number."""
    if not link_text or not group_number:
        return False
    # Match "ჯგუფი GROUP_NUMBER" so "2" doesn't match "2.1"
    escaped = re.escape(group_number)
    pattern = r"ჯგუფი\s+" + escaped + r"(?:\s|-|\()"
    return bool(re.search(pattern, link_text))


def groups_tab_url(page_source, base_url=START_URL):
    """Return the course's groups tab URL (course/groups/<id>/<n>) if the page links to it.
    BTU moved the groups table off course/index/<id> onto this separate tab."""
    m = re.search(r'href="([^"]*/course/groups/[^"]+)"', page_source or "")
    return urljoin(base_url, m.group(1)) if m else None


def open_groups_tab(driver):
    """Navigate to the groups tab when the current course page has no groups table. Returns True if it navigated."""
    try:
        page_source = driver.page_source
        if 'id="groups"' in page_source:
            return False
        tab_url = groups_tab_url(page_source, driver.current_url)
        if not tab_url:
            return False
        driver.get(tab_url)
        return True
    except Exception:
        return False


# Result of trying to choose a group on the current page
ALREADY_CHOSEN = "already_chosen"
CLICKED = "clicked"
NOT_CLICKABLE = "not_clickable"
NOT_FOUND = "not_found"


def try_choose_group_on_page(driver, wait, group_number):
    """
    On current page, find row for group_number and try to click 'არჩევა'.
    Returns ALREADY_CHOSEN | CLICKED | NOT_CLICKABLE | NOT_FOUND.
    """
    if not group_number:
        return NOT_FOUND
    try:
        try:
            wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "a.group_title")))
        except Exception:
            pass
        group_links = driver.find_elements(By.CSS_SELECTOR, "a.group_title")
        target_row = None
        for link in group_links:
            try:
                text = (link.text or "").strip()
                if _group_row_matches(group_number, text):
                    target_row = link.find_element(By.XPATH, "./ancestor::tr[1]")
                    break
            except Exception:
                continue
        if not target_row:
            return NOT_FOUND
        # Skip if this course is already chosen this semester
        try:
            already_chosen_el = target_row.find_elements(
                By.CSS_SELECTOR,
                "span[data-original-title*='უკვე არჩეული'], a.chooseGroup[data-msg*='უკვე არჩეული']"
            )
            if already_chosen_el:
                return ALREADY_CHOSEN
        except Exception:
            pass
        # Only click the *clickable* "არჩევა" (btn-primary). Never a data-type="delete" button: it shares the
        # chooseGroup class, and the Enter presses below would confirm unregistering from the course.
        try:
            choose_btn = target_row.find_element(
                By.CSS_SELECTOR,
                "a.chooseGroup.btn-primary:not([disabled]):not([data-type='delete'])"
            )
        except Exception:
            return NOT_CLICKABLE
        choose_btn.click()
        time.sleep(0.5)
        body = driver.find_element(By.TAG_NAME, "body")
        for _ in range(5):
            body.send_keys(Keys.RETURN)
            time.sleep(0.3)
        return CLICKED
    except Exception:
        return NOT_CLICKABLE


def open_course_tabs(driver, wait, course_group_list):
    """Open one tab per (url, group). Returns list of (window_handle, url, group_number)."""
    if not course_group_list:
        return []
    result = []
    for i, (url, group) in enumerate(course_group_list):
        if i == 0:
            driver.get(url)
        else:
            driver.execute_script("window.open('');")
            driver.switch_to.window(driver.window_handles[-1])
            driver.get(url)
        open_groups_tab(driver)
        try:
            wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "a.group_title")))
        except Exception:
            pass
        result.append((driver.current_window_handle, url, group))
    return result


def click_login(driver, wait):
    try:
        el = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, LOGIN_SELECTOR)))
        el.click()
        print("Clicked login")
        time.sleep(0.5)
        return True
    except Exception:
        return False


def click_active_button(driver, wait):
    try:
        buttons = driver.find_elements(By.CSS_SELECTOR, BUTTONS_SELECTOR)
        for btn in buttons:
            if not btn.is_displayed():
                continue
            classes = btn.get_attribute("class") or ""
            if ACTIVE_BUTTON_CLASS and ACTIVE_BUTTON_CLASS in classes:
                btn.click()
                print("Clicked action button")
                return True
        # If no “active” class, click first visible button
        for btn in buttons:
            if btn.is_displayed() and btn.is_enabled():
                btn.click()
                print("Clicked first visible action button")
                return True
    except Exception:
        pass
    return False


def click_bookmark(driver, wait):
    try:
        el = driver.find_element(By.CSS_SELECTOR, BOOKMARK_SELECTOR)
        if el.is_displayed() and el.is_enabled():
            el.click()
            print("Clicked bookmark")
            return True
    except Exception:
        pass
    return False


def wait_until_chooser_resumed():
    """Block until the user resumes the chooser from the dashboard (paused state is stored in DB)."""
    while get_chooser_paused():
        time.sleep(1.5)


class SeleniumBrowser:
    """Adapts a Selenium Chrome driver to the chooser_engine.Browser protocol.

    Translates dead-driver / crash errors into BrowserCrashed so the engine kills and restarts Chrome,
    and packs navigate + follow-groups-tab + click-არჩევა into one choose() call. Uses a persistent
    profile so re-login after a registration-day kick is a single Google redirect."""

    start_url = START_URL

    def __init__(self):
        self.driver = None
        self.wait = None

    def start(self):
        self.driver = create_driver(user_data_dir=get_chrome_profile_dir())
        self.wait = WebDriverWait(self.driver, timeout=10)
        try:
            self.driver.get(START_URL)
        except WebDriverException as e:
            raise chooser_engine.BrowserCrashed(str(e))

    def quit(self):
        if self.driver is not None:
            try:
                self.driver.quit()
            finally:
                self.driver = None

    def current_url(self):
        try:
            return self.driver.current_url
        except WebDriverException as e:
            raise chooser_engine.BrowserCrashed(str(e))

    def page_source(self):
        try:
            return self.driver.page_source
        except WebDriverException as e:
            raise chooser_engine.BrowserCrashed(str(e))

    def get(self, url):
        try:
            self.driver.get(url)
        except WebDriverException as e:
            raise chooser_engine.BrowserCrashed(str(e))

    def login(self):
        try:
            wait_for_google_login(self.driver, self.wait, max_wait_2fa_seconds=90)
        except WebDriverException as e:
            raise chooser_engine.BrowserCrashed(str(e))

    def choose(self, url, group):
        try:
            self.driver.get(url)
            open_groups_tab(self.driver)
            dismiss_sign_in_to_chrome_prompt(self.driver)
            try:
                self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "a.group_title")))
            except Exception:
                pass
            return try_choose_group_on_page(self.driver, self.wait, group)
        except WebDriverException as e:
            raise chooser_engine.BrowserCrashed(str(e))


def _chooser_start_epoch():
    """Parse the dashboard 'start choosing at' setting (datetime-local, user's local time) to epoch, or None."""
    raw = (get_chooser_start_at() or "").strip()
    if not raw:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        log_activity("Chooser schedule ignored", f"Could not read start time {raw!r}; starting immediately")
        return None


def run_registration_chooser():
    """Registration-day chooser: schedule + pre-login + fast recovery + verify, via chooser_engine."""
    targets = [{"url": u, "group": g} for u, g in _load_course_list()]
    cfg = chooser_engine.ChooserConfig(
        start_at=_chooser_start_epoch(),
        prelogin_seconds=int(get_chooser_prelogin_minutes() * 60),
        retry_seconds=get_chooser_retry_seconds(),
    )
    rc = chooser_engine.RegistrationChooser(
        SeleniumBrowser(),
        [(t["url"], t["group"]) for t in targets],
        config=cfg,
        is_paused=get_chooser_paused,
        log=log_activity,
        on_state=lambda **kw: set_chooser_stats(kw),
        on_success=lambda url, group, already: _notify_chooser_success(url, group, already=already),
    )
    rc.run()


def main():
    wait_until_chooser_resumed()
    log_activity("Chooser resumed", "Starting browser")
    # Registration-day flow: schedule, pre-login, fast re-login through the outage, verify each choice.
    if not _load_course_list():
        log_activity("No targets in dashboard", "Add courses to auto-choose, then resume")
        while not get_chooser_paused() and not _load_course_list():
            time.sleep(3)
    run_registration_chooser()
    # After a completed run (or a pause), idle so the dashboard/discovery keep running; the outer
    # __main__ loop re-enters main() when the user resumes or edits targets.
    while get_chooser_paused():
        time.sleep(2)
    return


def _legacy_main():
    wait_until_chooser_resumed()
    log_activity("Chooser resumed", "Starting browser")
    driver = create_driver()
    wait = WebDriverWait(driver, timeout=10)

    try:
        log_activity("Browser started", "Opening classroom.btu.edu.ge")
        driver.get(START_URL)
        time.sleep(2)
        wait_for_google_login(driver, wait)
        log_activity("Login done", "Proceeding to courses")

        if get_single_tab():
            # One tab: cycle through courses (no tab switching, no focus stealing)
            while True:
                wait_until_chooser_resumed()
                course_group_list = _load_course_list()
                if not course_group_list:
                    print("No courses to choose. Add courses from the dashboard (Courses to auto-choose).")
                    log_activity("No targets in dashboard", "Idle")
                    time.sleep(5)
                    continue
                done = [False] * len(course_group_list)
                print(f"Single-tab mode: cycling through {len(course_group_list)} course(s) in one tab.")
                log_activity("Started single-tab mode", f"{len(course_group_list)} course(s)")
                dismiss_sign_in_to_chrome_prompt(driver)
                for i, (url, group) in enumerate(course_group_list):
                    if done[i]:
                        continue
                    try:
                        driver.get(url)
                        open_groups_tab(driver)
                        try:
                            wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "a.group_title")))
                        except Exception:
                            pass
                        status = try_choose_group_on_page(driver, wait, group)
                        if status == ALREADY_CHOSEN:
                            print(f"Course {i + 1} (group {group}): already chosen. Done.")
                            log_activity("Already chosen", f"Course {i + 1} group {group}")
                            _notify_chooser_success(url, group, already=True)
                            done[i] = True
                        elif status == CLICKED:
                            print(f"Course {i + 1} (group {group}): clicked არჩევა and confirmed. Done.")
                            log_activity("Clicked არჩევა and confirmed", f"Course {i + 1} group {group}")
                            _notify_chooser_success(url, group, already=False)
                            done[i] = True
                        elif status == NOT_CLICKABLE:
                            sleep_sec = get_chooser_retry_seconds() + random() * 0.5
                            print(f"Course {i + 1} (group {group}): not clickable, retry in {sleep_sec:.1f}s")
                            log_activity("Not clickable, retrying", f"Course {i + 1} group {group}")
                            time.sleep(sleep_sec)
                        else:
                            time.sleep(get_chooser_retry_seconds() + random() * 0.5)
                    except Exception as e:
                        print(f"Course {i + 1} error: {e}")
                        log_activity("Error", f"Course {i + 1}: {e}")
                        time.sleep(get_chooser_retry_seconds() + random() * 0.5)
                if all(done):
                    print("All courses done. Keeping browser open until you close it.")
                    log_activity("All courses done", "Keeping browser open")
                    time.sleep(5)
                else:
                    time.sleep(get_chooser_retry_seconds() + random() * 0.5)
        else:
            # Multi-tab: one tab per course (may steal focus when switching)
            course_group_list = _load_course_list()
            if not course_group_list:
                print("No courses to choose. Add courses from the dashboard (Courses to auto-choose).")
                log_activity("No targets in dashboard", "Idle")
                while True:
                    time.sleep(5)
                return
            print(f"Opening {len(course_group_list)} course tab(s)...")
            log_activity("Opening tabs", f"{len(course_group_list)} tab(s)")
            tabs = open_course_tabs(driver, wait, course_group_list)
            done = [False] * len(course_group_list)
            while True:
                wait_until_chooser_resumed()
                dismiss_sign_in_to_chrome_prompt(driver)
                for i, (handle, url, group) in enumerate(tabs):
                    if done[i]:
                        continue
                    try:
                        driver.switch_to.window(handle)
                        status = try_choose_group_on_page(driver, wait, group)
                        if status == ALREADY_CHOSEN:
                            print(f"Tab {i + 1} (group {group}): already chosen. Done.")
                            log_activity("Already chosen", f"Tab {i + 1} group {group}")
                            _notify_chooser_success(url, group, already=True)
                            done[i] = True
                        elif status == CLICKED:
                            print(f"Tab {i + 1} (group {group}): clicked არჩევა and confirmed. Done.")
                            log_activity("Clicked არჩევა and confirmed", f"Tab {i + 1} group {group}")
                            _notify_chooser_success(url, group, already=False)
                            done[i] = True
                        elif status == NOT_CLICKABLE:
                            driver.refresh()
                            sleep_sec = get_chooser_retry_seconds() + random() * 0.5
                            print(f"Tab {i + 1} (group {group}): not clickable, refresh and retry in {sleep_sec:.1f}s")
                            log_activity("Not clickable, refresh", f"Tab {i + 1} group {group}")
                            time.sleep(sleep_sec)
                        else:
                            driver.refresh()
                            time.sleep(get_chooser_retry_seconds() + random() * 0.5)
                    except Exception as e:
                        print(f"Tab {i + 1} error: {e}")
                        log_activity("Error", f"Tab {i + 1}: {e}")
                        try:
                            driver.refresh()
                        except Exception:
                            pass
                        time.sleep(get_chooser_retry_seconds() + random() * 0.5)
                if all(done):
                    print("All courses done. Keeping browser open until you close it.")
                    log_activity("All courses done", "Keeping browser open")
                    time.sleep(5)
                else:
                    time.sleep(get_chooser_retry_seconds() + random() * 0.5)
    finally:
        driver.quit()


def run_dashboard():
    """Start Flask dashboard (activity, courses, notifications). Background sync starts automatically."""
    from db import init_db
    init_db()
    from app_dashboard import app, start_background_sync, setup_dashboard
    setup_dashboard()
    start_background_sync()
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    # Start dashboard in background so one command runs both chooser + dashboard
    port = int(os.environ.get("PORT", "5001"))
    dash = threading.Thread(target=run_dashboard, daemon=True)
    dash.start()
    time.sleep(1.2)
    print(f"Dashboard: http://127.0.0.1:{port}")
    # Run chooser in main thread; retry on chromedriver failure so dashboard stays up
    while True:
        try:
            main()
            break
        except WebDriverException as e:
            if "Can not connect to the Service" in str(e):
                print(
                    "\nChooser could not start chromedriver. Dashboard is still running at http://127.0.0.1:{port}\n"
                    "In another Terminal run:  xattr -cr ~/.wdm/drivers/chromedriver\n"
                    "If macOS showed a security dialog, click Allow for chromedriver. Retrying in 60s...\n"
                )
                time.sleep(60)
            else:
                raise
