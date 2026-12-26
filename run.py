import argparse
import socket
import sys
import threading
import time
import webbrowser

import uvicorn

from backend.config import DATA_DIR, DEFAULT_PORT


def _fix_windowless_streams() -> None:
    """Under pythonw.exe, stdout/stderr are None, which crashes uvicorn's default logger."""
    log_path = DATA_DIR / "server.log"
    if sys.stdout is None:
        sys.stdout = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _open_browser_when_ready(port: int) -> None:
    url = f"http://127.0.0.1:{port}"
    for _ in range(40):
        if _port_in_use(port):
            webbrowser.open(url)
            return
        time.sleep(0.25)


def main() -> None:
    _fix_windowless_streams()

    parser = argparse.ArgumentParser(description="GarminYTM Sync Server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--open", action="store_true", help="Ouvrir l'interface web dans le navigateur")
    args = parser.parse_args()

    if _port_in_use(args.port):
        if args.open:
            webbrowser.open(f"http://127.0.0.1:{args.port}")
        print(f"GarminYTM Sync tourne deja sur http://127.0.0.1:{args.port}")
        return

    if args.open:
        threading.Thread(target=_open_browser_when_ready, args=(args.port,), daemon=True).start()

    uvicorn.run(
        "backend.app:app",
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
        use_colors=False,
    )


if __name__ == "__main__":
    main()
