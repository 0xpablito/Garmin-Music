import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
AUDIO_DIR = DATA_DIR / "audio"
COVERS_DIR = DATA_DIR / "covers"
TOOLS_DIR = ROOT_DIR / "tools"
FRONTEND_DIR = ROOT_DIR / "frontend"

DB_PATH = DATA_DIR / "garmin_ytm.db"
YTM_AUTH_PATH = DATA_DIR / "ytm_browser_auth.json"
TIDAL_AUTH_PATH = DATA_DIR / "tidal_session.json"
CLOUDFLARED_EXE = TOOLS_DIR / ("cloudflared.exe" if sys.platform == "win32" else "cloudflared")

DEFAULT_PORT = 8765
SUBSONIC_API_VERSION = "1.16.1"

for _d in (DATA_DIR, AUDIO_DIR, COVERS_DIR, TOOLS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
