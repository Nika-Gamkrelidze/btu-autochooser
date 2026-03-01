# btu-autochooser
Auto-chooser for BTU course registration (Selenium + dashboard).

- **One command:** `python3 main.py` — starts both the **chooser** (browser) and the **dashboard** (http://127.0.0.1:5001). Open the dashboard in another tab to see activity, courses, and notifications.
- **main.py** – Log in to classroom.btu.edu.ge, open courses from the **dashboard** (Courses to auto-choose), and auto-click "არჩევა" when a group becomes available (runs until you close the browser).
- **Dashboard** – Web UI for live activity, course list, three notification panels (course changes, new courses, chosen by auto-chooser), **Courses to auto-choose** (add URL + group manually or pick from discovered courses), and background sync. Served automatically when you run `main.py`, or run `python3 app_dashboard.py` for dashboard only (port 5001).
- **Discovery** – Crawls course URLs (`/ge/student/me/course/index/1` … `N`), detects non-empty pages, and saves course name + groups to local SQLite (`btu.db`). Runs automatically while the app is running (uses same Gmail login).

**Docker (overnight hosting):** Run headless in a container. Create `.env` with `GMAIL_USER` and `GMAIL_PASSWORD`, then:
```bash
docker compose up -d --build
```
Dashboard: http://localhost:5001. Data persists in a Docker volume. Stop with `docker compose down`.

**Troubleshooting (chromedriver on macOS):** If you see "Can not connect to the Service", run in Terminal: `xattr -cr ~/.wdm/drivers/chromedriver` then restart the app. If a security dialog appeared for chromedriver, click **Allow**. The app will retry every 60s so you can run the command while the dashboard stays running.

![Screenshot 2023-09-13 170900](https://github.com/datotoda/btu-autochooser/assets/43440580/e27f9c60-499f-4f14-b2e6-01fb0931eefb)
![New Project](https://github.com/datotoda/btu-autochooser/assets/43440580/5637dcd0-260c-4d77-84c5-e5a0212d87f1)
![New Project (1)](https://github.com/datotoda/btu-autochooser/assets/43440580/3d94378a-98e8-472b-9580-c64dfbc608fa)
![New Project (2)](https://github.com/datotoda/btu-autochooser/assets/43440580/c89d9144-7ba5-424f-8658-7c2d38df7afa)
