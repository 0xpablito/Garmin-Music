import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

from backend.config import CLOUDFLARED_EXE, DEFAULT_PORT
from backend.db import get_setting

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
NO_WINDOW_FLAG = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0
TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)


def _get_cloudflared_download_url() -> tuple[str, bool]:
    """Return (download_url, is_tgz) for the current OS & CPU architecture."""
    base = "https://github.com/cloudflare/cloudflared/releases/latest/download"
    machine = platform.machine().lower()
    if IS_WINDOWS:
        return f"{base}/cloudflared-windows-amd64.exe", False
    if IS_MACOS:
        if machine in ("arm64", "aarch64"):
            return f"{base}/cloudflared-darwin-arm64.tgz", True
        return f"{base}/cloudflared-darwin-amd64.tgz", True
    # Linux fallback
    if machine in ("arm64", "aarch64"):
        return f"{base}/cloudflared-linux-arm64", False
    return f"{base}/cloudflared-linux-amd64", False


class TunnelManager:
    def __init__(self, port: int = DEFAULT_PORT) -> None:
        self.port = port
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._mode: str = "stopped"
        self._public_url: str = ""
        self._status: str = "stopped"  # stopped | starting | running | error
        self._error: str = ""
        self._permanent: bool = False

    def _find_tailscale(self) -> Optional[str]:
        on_path = shutil.which("tailscale")
        if on_path:
            return on_path
        candidates = (
            (
                Path(r"C:\Program Files\Tailscale\tailscale.exe"),
                Path(r"C:\Program Files (x86)\Tailscale\tailscale.exe"),
            )
            if IS_WINDOWS
            else (
                Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
                Path("/opt/homebrew/bin/tailscale"),
                Path("/usr/local/bin/tailscale"),
            )
        )
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)
        return None

    def detect_tailscale(self) -> Dict[str, Any]:
        ts_bin = self._find_tailscale()
        if not ts_bin:
            return {"installed": False, "logged_in": False, "dns_name": "", "funnel_url": ""}
        try:
            proc = subprocess.run(
                [ts_bin, "status", "--json"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0:
                return {"installed": True, "logged_in": False, "dns_name": "", "funnel_url": ""}
            data = json.loads(proc.stdout)
            dns_name = (data.get("Self") or {}).get("DNSName", "").rstrip(".")
            is_running = data.get("BackendState") == "Running"
            if not dns_name or not is_running:
                return {"installed": True, "logged_in": False, "dns_name": dns_name, "funnel_url": f"https://{dns_name}" if dns_name else ""}
            return {
                "installed": True,
                "logged_in": True,
                "dns_name": dns_name,
                "funnel_url": f"https://{dns_name}",
            }
        except Exception:
            return {"installed": True, "logged_in": False, "dns_name": "", "funnel_url": ""}

    def _find_cloudflared(self) -> Optional[Path]:
        if CLOUDFLARED_EXE.exists() and CLOUDFLARED_EXE.stat().st_size > 1_000_000:
            return CLOUDFLARED_EXE
        on_path = shutil.which("cloudflared")
        if on_path:
            return Path(on_path)
        return None

    def _ensure_cloudflared(self) -> Path:
        found = self._find_cloudflared()
        if found:
            return found

        with self._lock:
            self._status = "starting"
            self._error = ""
        url, is_tgz = _get_cloudflared_download_url()
        tmp = CLOUDFLARED_EXE.with_suffix(".tgz.downloading" if is_tgz else ".downloading")
        try:
            with httpx.Client(timeout=120.0, follow_redirects=True) as client:
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with tmp.open("wb") as f:
                        for chunk in resp.iter_bytes(chunk_size=131072):
                            if chunk:
                                f.write(chunk)
            if is_tgz:
                with tarfile.open(tmp, "r:gz") as tf:
                    member = next(
                        (m for m in tf.getmembers() if m.isfile() and os.path.basename(m.name) == "cloudflared"),
                        None,
                    )
                    if not member:
                        raise RuntimeError("Binaire cloudflared introuvable dans l'archive .tgz.")
                    extracted = tf.extractfile(member)
                    if not extracted:
                        raise RuntimeError("Impossible d'extraire cloudflared.")
                    CLOUDFLARED_EXE.write_bytes(extracted.read())
                tmp.unlink(missing_ok=True)
            else:
                tmp.replace(CLOUDFLARED_EXE)

            if not IS_WINDOWS:
                CLOUDFLARED_EXE.chmod(CLOUDFLARED_EXE.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            return CLOUDFLARED_EXE
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Impossible de télécharger cloudflared : {exc}") from exc

    def _read_cloudflared_output(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for raw_line in iter(proc.stderr.readline, ""):
            if not raw_line:
                break
            match = TRYCLOUDFLARE_RE.search(raw_line)
            if match:
                with self._lock:
                    if self._proc is proc:
                        self._public_url = match.group(0)
                        self._status = "running"
                        self._error = ""
            elif "Registered tunnel connection" in raw_line:
                with self._lock:
                    if self._proc is proc and self._mode == "cloudflare_named":
                        self._status = "running"
                        self._error = ""
        # Process exited
        with self._lock:
            if self._proc is proc:
                if self._status != "stopped":
                    self._status = "error"
                    if not self._error:
                        self._error = "Le tunnel Cloudflare s'est arrêté."
                self._proc = None

    def start(self, mode: Optional[str] = None) -> Dict[str, Any]:
        target_mode = mode or get_setting("tunnel_mode", "cloudflare_quick")
        self.stop()

        if target_mode == "custom":
            url = (get_setting("custom_public_url", "") or "").strip().rstrip("/")
            with self._lock:
                self._mode = "custom"
                self._public_url = url
                self._permanent = True
                self._status = "running" if url.startswith("https://") else "error"
                self._error = "" if url.startswith("https://") else "Renseigne une URL HTTPS valide."
            return self.status()

        if target_mode == "tailscale":
            ts_bin = self._find_tailscale()
            if not ts_bin:
                with self._lock:
                    self._mode = "tailscale"
                    self._status = "error"
                    self._error = "Tailscale n'est pas installé sur ce PC (installe-le sur tailscale.com)."
                return self.status()

            with self._lock:
                self._mode = "tailscale"
                self._status = "starting"
                self._error = ""

            try:
                if IS_WINDOWS:
                    # On Windows, tailscale-ipn.exe loads the user profile into tailscaled.
                    ts_gui = Path(ts_bin).parent / "tailscale-ipn.exe"
                    if ts_gui.exists():
                        chk = subprocess.run(
                            ["tasklist", "/FI", "IMAGENAME eq tailscale-ipn.exe"],
                            capture_output=True,
                            text=True,
                            timeout=4,
                            creationflags=NO_WINDOW_FLAG,
                        )
                        if "tailscale-ipn.exe" not in (chk.stdout or ""):
                            subprocess.Popen(
                                [str(ts_gui)],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=NO_WINDOW_FLAG,
                            )
                            time.sleep(2.5)
                elif IS_MACOS:
                    # On macOS, open Tailscale.app in the background if installed
                    if Path("/Applications/Tailscale.app").exists():
                        chk = subprocess.run(
                            ["pgrep", "-x", "Tailscale"],
                            capture_output=True,
                            timeout=4,
                        )
                        if chk.returncode != 0:
                            subprocess.Popen(
                                ["open", "-g", "-a", "Tailscale"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                            time.sleep(2.5)

                # Automatically reconnect Tailscale
                subprocess.run(
                    [ts_bin, "up"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    creationflags=NO_WINDOW_FLAG,
                )

                ts = self.detect_tailscale()
                for _ in range(15):
                    if ts["logged_in"]:
                        break
                    time.sleep(0.5)
                    ts = self.detect_tailscale()

                if not ts["logged_in"]:
                    with self._lock:
                        self._mode = "tailscale"
                        self._status = "error"
                        self._error = "Connecte-toi une fois dans Tailscale pour autoriser ce PC."
                    return self.status()

                res = subprocess.run(
                    [ts_bin, "funnel", "--bg", str(self.port)],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or "Active Funnel dans ta console admin Tailscale.").strip()
                    with self._lock:
                        self._mode = "tailscale"
                        self._status = "error"
                        self._error = err[:300]
                    return self.status()
                with self._lock:
                    self._mode = "tailscale"
                    self._public_url = ts["funnel_url"]
                    self._permanent = True
                    self._status = "running"
                    self._error = ""
                return self.status()
            except Exception as exc:
                with self._lock:
                    self._mode = "tailscale"
                    self._status = "error"
                    self._error = str(exc)
                return self.status()

        # Cloudflare Quick or Named Tunnel
        def _launch_cf() -> None:
            try:
                cf_exe = self._ensure_cloudflared()
                if target_mode == "cloudflare_named":
                    token = (get_setting("cloudflare_token", "") or "").strip()
                    custom_url = (get_setting("custom_public_url", "") or "").strip().rstrip("/")
                    if not token:
                        with self._lock:
                            self._status = "error"
                            self._error = "Token Cloudflare Tunnel manquant dans les réglages."
                        return
                    cmd = [str(cf_exe), "tunnel", "--no-autoupdate", "run", "--token", token]
                    permanent = True
                    preset_url = custom_url
                else:
                    cmd = [
                        str(cf_exe),
                        "tunnel",
                        "--no-autoupdate",
                        "--url",
                        f"http://127.0.0.1:{self.port}",
                    ]
                    permanent = False
                    preset_url = ""

                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                with self._lock:
                    self._proc = proc
                    self._mode = target_mode
                    self._permanent = permanent
                    self._public_url = preset_url
                    self._status = "starting"
                    self._error = ""

                t = threading.Thread(
                    target=self._read_cloudflared_output, args=(proc,), daemon=True
                )
                t.start()
            except Exception as exc:
                with self._lock:
                    self._status = "error"
                    self._error = str(exc)

        with self._lock:
            self._mode = target_mode
            self._status = "starting"
            self._error = ""
            self._public_url = ""

        threading.Thread(target=_launch_cf, daemon=True, name="cf-tunnel-launch").start()
        # Brief wait so fast starts already return URL
        for _ in range(10):
            time.sleep(0.2)
            st = self.status()
            if st["status"] in ("running", "error"):
                break
        return self.status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            proc = self._proc
            prev_mode = self._mode
            self._proc = None
            self._status = "stopped"
            self._error = ""
            self._public_url = ""
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=4)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if prev_mode == "tailscale":
            ts_bin = self._find_tailscale()
            if ts_bin:
                for ts_args in (["funnel", "reset"], ["down"]):
                    try:
                        subprocess.run(
                            [ts_bin, *ts_args],
                            capture_output=True,
                            timeout=8,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    except Exception:
                        pass
                # Also close the Tailscale tray/menu-bar app if running
                if IS_WINDOWS:
                    try:
                        subprocess.run(
                            ["taskkill", "/F", "/IM", "tailscale-ipn.exe"],
                            capture_output=True,
                            timeout=4,
                            creationflags=NO_WINDOW_FLAG,
                        )
                    except Exception:
                        pass
                elif IS_MACOS:
                    try:
                        subprocess.run(
                            ["osascript", "-e", 'quit app "Tailscale"'],
                            capture_output=True,
                            timeout=4,
                        )
                    except Exception:
                        pass
        return self.status()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "mode": self._mode,
                "status": self._status,
                "public_url": self._public_url,
                "permanent": self._permanent,
                "error": self._error,
                "cloudflared_ready": self._find_cloudflared() is not None,
                "tailscale": self.detect_tailscale(),
            }


tunnel_manager = TunnelManager(port=DEFAULT_PORT)
