"""
Registration-day chooser engine.

On registration day BTU force-logs-out everyone at the start time, the site goes down for a few
seconds, then lets users back in slowly and partially — an already-logged-in browser can be kicked
mid-run. This engine keeps trying to log in and click "არჩევა" for each target group, fast, until
every target is chosen: it detects the logged-out / site-down / Google-blocked / crashed states and
reacts (re-login, wait, or kill+restart the browser with backoff), and it verifies each choice.

The Selenium details live behind the `Browser` protocol (see SeleniumBrowser in main.py). Everything
here is driven by that protocol plus injected `now`/`sleep`/`is_paused`/`log`/`on_state`/`on_success`
callables, so the whole loop — including the outage/kick/ban scenario — is tested against a fake
browser and a fake clock with no real Chrome and no BTU traffic.
"""

# Page states the engine reacts to
READY = "ready"                 # a logged-in BTU page (course/groups list, dashboard, etc.)
LOGGED_OUT = "logged_out"       # BTU login page / redirected to /login
GOOGLE_LOGIN = "google_login"   # on accounts.google.com, sign-in in progress
GOOGLE_BLOCKED = "google_blocked"  # Google is refusing us (unusual traffic / captcha / too many attempts)
SITE_DOWN = "site_down"         # empty/5xx/Cloudflare challenge — BTU not serving yet
UNKNOWN = "unknown"

# Choose outcomes (mirror main.try_choose_group_on_page)
ALREADY_CHOSEN = "already_chosen"
CLICKED = "clicked"
NOT_CLICKABLE = "not_clickable"
NOT_FOUND = "not_found"

_GOOGLE_BLOCK_MARKERS = (
    "unusual traffic", "automated queries", "recaptcha", "/sorry/", "captcha",
    "couldn't sign you in", "verify it", "try again later", "too many",
    " არაჩვეულებრივი", "ბოტ",
)
_CF_CHALLENGE_MARKERS = ("challenge-platform", "cf-chl", "Just a moment", "Checking your browser", "cf-error")
# Markers that a BTU page is really logged in and rendered
_BTU_READY_MARKERS = ('id="groups"', "<legend", "navbar", "student/me")


class BrowserCrashed(Exception):
    """The browser/driver is dead or unreachable; the loop should restart it."""


def classify_page(url, page_source):
    """Classify the current page into one of the state constants above.

    Pure function over (url, html) so it is unit-tested directly. Order matters: Google states are
    checked first (we may be mid-login on accounts.google.com), then explicit BTU login, then
    down/challenge, then a positively-rendered BTU page, else UNKNOWN (treated as a soft retry)."""
    u = (url or "").lower()
    h = page_source or ""
    hl = h.lower()
    if "accounts.google.com" in u or "/signin/" in u:
        if any(m in hl for m in _GOOGLE_BLOCK_MARKERS):
            return GOOGLE_BLOCKED
        return GOOGLE_LOGIN
    if any(m in hl for m in _GOOGLE_BLOCK_MARKERS) and "google" in u:
        return GOOGLE_BLOCKED
    if "/login" in u or 'id="loginform"' in hl or "login/trylogin" in hl:
        return LOGGED_OUT
    if not h.strip() or len(h) < 200:
        return SITE_DOWN
    if any(m.lower() in hl for m in _CF_CHALLENGE_MARKERS):
        return SITE_DOWN
    if "btu.edu.ge" in u and any(m.lower() in hl for m in _BTU_READY_MARKERS):
        return READY
    return UNKNOWN


def _backoff(attempt, base, cap):
    """Exponential backoff (deterministic, no jitter so tests are stable): base, 2*base, 4*base … capped."""
    return min(cap, base * (2 ** max(0, attempt)))


class ChooserConfig:
    def __init__(self, start_at=None, prelogin_seconds=180, retry_seconds=1.0,
                 poll_seconds=0.5, max_login_attempts=4, page_timeout=8.0,
                 restart_base_seconds=3.0, restart_cap_seconds=60.0, verify=True):
        self.start_at = start_at                      # epoch seconds to begin clicking, or None = immediately
        self.prelogin_seconds = prelogin_seconds      # log in this many seconds before start_at and stay warm
        self.retry_seconds = retry_seconds            # wait between choose attempts on a not-yet-open group
        self.poll_seconds = poll_seconds              # granularity of scheduled waits (keeps pause responsive)
        self.max_login_attempts = max_login_attempts  # consecutive login failures before killing the browser
        self.page_timeout = page_timeout              # per-navigation budget the Browser should honor
        self.restart_base_seconds = restart_base_seconds
        self.restart_cap_seconds = restart_cap_seconds
        self.verify = verify                          # reload and confirm each click actually took


class RegistrationChooser:
    """Drives a Browser through pre-login, the outage, and choosing, until every target is chosen or paused."""

    def __init__(self, browser, targets, config=None, now=None, sleep=None,
                 is_paused=None, log=None, on_state=None, on_success=None):
        import time as _time
        self.browser = browser
        self.targets = list(targets)
        self.cfg = config or ChooserConfig()
        self._now = now or _time.time
        self._sleep = sleep or _time.sleep
        self._is_paused = is_paused or (lambda: False)
        self._log = log or (lambda msg, detail=None: None)
        self._on_state = on_state or (lambda **kw: None)
        self._on_success = on_success or (lambda url, group, already: None)
        self.done = [False] * len(self.targets)
        self.login_failures = 0
        self.restart_attempt = 0
        self.phase = "idle"

    # --- helpers -----------------------------------------------------------
    def _state(self, **extra):
        remaining = None
        if self.cfg.start_at is not None:
            remaining = max(0, int(self.cfg.start_at - self._now()))
        self._on_state(
            phase=self.phase,
            chosen=sum(1 for d in self.done if d),
            total=len(self.targets),
            seconds_to_start=remaining,
            login_failures=self.login_failures,
            **extra,
        )

    def _interruptible_sleep(self, seconds):
        """Sleep in small slices so a pause/stop from the dashboard is noticed promptly. Returns False if paused."""
        end = self._now() + max(0.0, seconds)
        while self._now() < end:
            if self._is_paused():
                return False
            self._sleep(min(self.cfg.poll_seconds, end - self._now()))
        return not self._is_paused()

    def _current_state(self):
        try:
            return classify_page(self.browser.current_url(), self.browser.page_source())
        except BrowserCrashed:
            raise
        except Exception:
            # A dead driver often raises here; treat as crash so the caller restarts it
            raise BrowserCrashed("could not read current page")

    def _restart_browser(self):
        wait = _backoff(self.restart_attempt, self.cfg.restart_base_seconds, self.cfg.restart_cap_seconds)
        self.restart_attempt += 1
        self._log("Restarting browser", f"Attempt {self.restart_attempt}; waiting {int(wait)}s first")
        self.phase = "restarting"
        self._state(detail="restarting browser")
        try:
            self.browser.quit()
        except Exception:
            pass
        if not self._interruptible_sleep(wait):
            return False
        try:
            self.browser.start()
            self.login_failures = 0
            return True
        except Exception as e:
            self._log("Browser restart failed", str(e)[:200])
            return False

    def _try_login(self):
        """One login attempt. Returns True if it lands on a logged-in BTU page.

        Escalates on repeated failure: too many consecutive failures → kill + restart the browser
        (this is the Google-ban / wedged-login escape hatch)."""
        try:
            self.browser.login()
        except BrowserCrashed:
            raise
        except Exception as e:
            self._log("Login attempt error", str(e)[:200])
        try:
            state = self._current_state()
        except BrowserCrashed:
            raise
        if state == READY:
            self.login_failures = 0
            self.restart_attempt = 0
            return True
        self.login_failures += 1
        self._log("Login not confirmed", f"state={state}, failure {self.login_failures}/{self.cfg.max_login_attempts}")
        if state == GOOGLE_BLOCKED or self.login_failures >= self.cfg.max_login_attempts:
            raise BrowserCrashed(f"login blocked/stuck (state={state})")
        return False

    def ensure_healthy(self):
        """Make sure we are logged in and BTU is serving. Handles logout, outage, Google block, crash.

        Returns True when the browser is on a logged-in BTU page, False if paused. Restarts the browser
        (with backoff) on crash or Google block; keeps trying across the initial site-down window."""
        while not self._is_paused():
            try:
                state = self._current_state()
                if state == READY:
                    return True
                if state == SITE_DOWN:
                    self.phase = "waiting_site"
                    self._state(detail="BTU not responding yet")
                    self._log("BTU unavailable", "Site down/blocked; retrying")
                    try:
                        self.browser.get(self.browser.start_url)
                    except BrowserCrashed:
                        raise
                    except Exception:
                        pass
                    if not self._interruptible_sleep(self.cfg.retry_seconds):
                        return False
                    continue
                if state in (LOGGED_OUT, GOOGLE_LOGIN, UNKNOWN):
                    self.phase = "logging_in"
                    self._state(detail="logging in")
                    if self._try_login():
                        self._log("Login done", "Session restored")
                        return True
                    if not self._interruptible_sleep(self.cfg.retry_seconds):
                        return False
                    continue
                if state == GOOGLE_BLOCKED:
                    raise BrowserCrashed("google blocked")
            except BrowserCrashed as e:
                self._log("Browser needs restart", str(e)[:200])
                if not self._restart_browser():
                    return False
                # after a restart we must log in again
                try:
                    if self._try_login():
                        self._log("Login done", "After browser restart")
                        return True
                except BrowserCrashed:
                    continue
        return False

    def _safe_choose(self, url, group):
        try:
            return self.browser.choose(url, group)
        except BrowserCrashed:
            raise
        except Exception as e:
            self._log("Choose error", f"{group}: {str(e)[:160]}")
            return NOT_CLICKABLE

    def _verify(self, url, group):
        """Reload the group's page and confirm the click took. Conservative: only ALREADY_CHOSEN counts.

        The exact 'chosen' markup can't be observed until registration opens, so a click that can't be
        positively confirmed is retried rather than assumed done."""
        if not self.cfg.verify:
            return True
        try:
            status = self.browser.choose(url, group)
        except BrowserCrashed:
            raise
        except Exception:
            return False
        return status == ALREADY_CHOSEN

    # --- main loop ---------------------------------------------------------
    def wait_for_start(self):
        """Block until prelogin window, log in and stay warm, then block until start_at. Respects pause."""
        if self.cfg.start_at is None:
            return not self._is_paused()
        prelogin_at = self.cfg.start_at - self.cfg.prelogin_seconds
        self.phase = "scheduled"
        self._state(detail="waiting for start time")
        while self._now() < prelogin_at:
            if not self._interruptible_sleep(min(self.cfg.poll_seconds * 4, prelogin_at - self._now())):
                return False
        # Pre-login and keep the session warm until the start moment
        self.phase = "prelogin"
        self._log("Pre-login", "Warming up the session before the start time")
        while self._now() < self.cfg.start_at:
            if self._is_paused():
                return False
            self.ensure_healthy()
            if not self._interruptible_sleep(min(5.0, max(0.0, self.cfg.start_at - self._now()))):
                return False
        return not self._is_paused()

    def run(self):
        """Run to completion: wait for start, then choose every target with full recovery. Returns done list."""
        try:
            self.browser.start()
        except Exception as e:
            self._log("Browser start failed", str(e)[:200])
        if not self.wait_for_start():
            self.phase = "paused"
            self._state(detail="paused before start")
            return self.done
        self.phase = "choosing"
        self._log("Choosing started", f"{len(self.targets)} target(s)")
        while not all(self.done):
            if self._is_paused():
                self.phase = "paused"
                self._state(detail="paused")
                return self.done
            if not self.ensure_healthy():
                self.phase = "paused"
                self._state(detail="paused")
                return self.done
            progressed = False
            for i, (url, group) in enumerate(self.targets):
                if self.done[i] or self._is_paused():
                    continue
                try:
                    status = self._safe_choose(url, group)
                    if status == ALREADY_CHOSEN:
                        self.done[i] = True
                        progressed = True
                        self._log("Already chosen", f"{group}")
                        self._on_success(url, group, True)
                    elif status == CLICKED:
                        if self._verify(url, group):
                            self.done[i] = True
                            progressed = True
                            self._log("Chosen and verified", f"{group}")
                            self._on_success(url, group, False)
                        else:
                            self._log("Click not confirmed, retrying", f"{group}")
                    self._state(detail=f"group {group}: {status}")
                except BrowserCrashed as e:
                    self._log("Browser crashed mid-choose", str(e)[:160])
                    self.ensure_healthy()
                    break
            if not all(self.done) and not progressed:
                if not self._interruptible_sleep(self.cfg.retry_seconds):
                    self.phase = "paused"
                    self._state(detail="paused")
                    return self.done
        self.phase = "done"
        self._state(detail="all targets chosen")
        self._log("All targets chosen", f"{len(self.targets)} course(s)")
        return self.done
