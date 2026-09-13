# BTU Auto-chooser — Python + Chrome for Selenium, runs headless in Docker
FROM python:3.12-slim

# Install Chromium (Chrome for Selenium; multi-arch: amd64 + arm64/Apple Silicon)
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    chromium-driver \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY main.py app_dashboard.py db.py discovery.py schedule_finder.py chooser_engine.py ./

# Data directory for SQLite DB (mounted as volume)
RUN mkdir -p /app/data

# Headless + single-tab for stable overnight runs (override via env if needed)
ENV HEADLESS=1
ENV SINGLE_TAB=1
ENV BTU_DB_PATH=/app/data/btu.db

EXPOSE 5001

CMD ["python3", "main.py"]
