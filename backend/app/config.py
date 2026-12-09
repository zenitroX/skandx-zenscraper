import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.getenv("ZS_DATA_DIR", BASE_DIR / "data"))
SNAPSHOT_DIR = DATA_DIR / "snapshots"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_DIR / 'zenscrape.db'}")
FRONTEND_DIST = Path(os.getenv("ZS_FRONTEND_DIST", BASE_DIR.parent / "frontend" / "dist"))

# Browser behaviour
NAV_TIMEOUT_MS = int(os.getenv("ZS_NAV_TIMEOUT_MS", "30000"))
IDLE_TIMEOUT_MS = int(os.getenv("ZS_IDLE_TIMEOUT_MS", "8000"))
MAX_PAGES = int(os.getenv("ZS_MAX_PAGES", "3"))
# Default: a normal Chrome user agent matching the real browser version and OS,
# so it agrees with what the browser reports elsewhere (client hints, platform).
USER_AGENT = os.getenv("ZS_USER_AGENT")

# Snapshots older than this are deleted when a new one is taken
SNAPSHOT_TTL_SECONDS = int(os.getenv("ZS_SNAPSHOT_TTL_SECONDS", str(24 * 3600)))

# The standard container installs Chromium. Custom deployments can select
# another installed Playwright channel and fall back to Chromium.
BROWSER_CHANNEL = os.getenv("ZS_BROWSER_CHANNEL", "chromium")

# Default browser locale and time zone (a proxy can override both, so they
# match the country of its IP address). Empty time zone = the server's.
LOCALE = os.getenv("ZS_LOCALE", "en-US")
TIMEZONE = os.getenv("ZS_TIMEZONE") or None

# Politeness: minimum pause between two page loads on the same site (a random
# 1-2x of this is used), and how often a blocked or failed run is retried.
MIN_DELAY_MS = int(os.getenv("ZS_MIN_DELAY_MS", "2000"))
RUN_RETRIES = int(os.getenv("ZS_RUN_RETRIES", "2"))
RETRY_BACKOFF_SECONDS = float(os.getenv("ZS_RETRY_BACKOFF_SECONDS", "5"))

# Page used by "Test proxy" to see the proxy's public IP and location
PROXY_CHECK_URL = os.getenv("ZS_PROXY_CHECK_URL", "https://ipinfo.io/json")

# Key that encrypts saved logins. If unset, one is generated in DATA_DIR.
SECRET_KEY = os.getenv("ZS_SECRET_KEY")

# Live login browsers close after this long without user input
LOGIN_SESSION_IDLE_SECONDS = int(os.getenv("ZS_LOGIN_SESSION_IDLE_SECONDS", "900"))
MAX_LOGIN_SESSIONS = int(os.getenv("ZS_MAX_LOGIN_SESSIONS", "3"))

# Security & Access Control
# Block SSRF to local/private IP ranges (127.0.0.1, 10.x, 192.168.x, 169.254.x, localhost).
# Set ZS_ALLOW_LOCAL_URLS=1 to permit local URLs (auto-detected when running tests).
ALLOW_LOCAL_URLS = os.getenv("ZS_ALLOW_LOCAL_URLS", "").lower() in ("1", "true", "yes") or "PYTEST_CURRENT_TEST" in os.environ

# Optional API key for authenticating API requests. If unset, the dashboard is open.
API_KEY = os.getenv("ZS_API_KEY", "").strip() or None

# Concurrency slot isolation: separate interactive pages (previews, tests) from background runs
MAX_INTERACTIVE_PAGES = int(os.getenv("ZS_MAX_INTERACTIVE_PAGES", "2"))
MAX_BATCH_PAGES = int(os.getenv("ZS_MAX_BATCH_PAGES", "2"))

# Scheduling interval in seconds for checking recurring templates
SCHEDULER_INTERVAL_SECONDS = int(os.getenv("ZS_SCHEDULER_INTERVAL", "30"))
