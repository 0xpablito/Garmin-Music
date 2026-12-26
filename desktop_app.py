import os
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn
import webview

from backend.config import DATA_DIR, DEFAULT_PORT
from backend.tunnel_manager import tunnel_manager


def _fix_windowless_streams() -> None:
    log_path = DATA_DIR / "server.log"
    if sys.stdout is None:
        sys.stdout = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> None:
    _fix_windowless_streams()

    server = None
    server_thread = None
    started_server = False

    if not _port_open(DEFAULT_PORT):
        config = uvicorn.Config(
            "backend.app:app",
            host="127.0.0.1",
            port=DEFAULT_PORT,
            log_level="warning",
            use_colors=False,
        )
        server = uvicorn.Server(config)
        # Prevent uvicorn from installing signal handlers in a non-main thread
        server.install_signal_handlers = lambda: None
        server_thread = threading.Thread(target=server.run, daemon=True, name="uvicorn-desktop")
        server_thread.start()
        started_server = True

        for _ in range(60):
            if _port_open(DEFAULT_PORT):
                break
            time.sleep(0.15)

    try:
        webview.create_window(
            title="GarminYTM",
            url=f"http://127.0.0.1:{DEFAULT_PORT}",
            width=1120,
            height=740,
            min_size=(820, 560),
            background_color="#000000",
        )
        if sys.platform == "win32":
            webview.start(gui="edgechromium")
        else:
            webview.start()
    finally:
        # Always tear down the HTTPS tunnel (Tailscale Funnel / Cloudflare) when the window closes
        try:
            tunnel_manager.stop()
        except Exception:
            pass
        if started_server and server is not None:
            server.should_exit = True
            if server_thread is not None:
                server_thread.join(timeout=3.0)
        os._exit(0)


if __name__ == "__main__":
    main()
