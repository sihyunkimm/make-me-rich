from __future__ import annotations

import socket
import sys
import time
import webbrowser


def wait_until_ready(host: str, port: int, attempts: int = 240) -> bool:
    for _ in range(attempts):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def open_dashboard_when_ready(host: str, port: int) -> bool:
    if not wait_until_ready(host, port):
        return False
    try:
        return bool(webbrowser.open(f"http://{host}:{port}/"))
    except (OSError, webbrowser.Error):
        return False


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    try:
        port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
    except ValueError:
        port = 8765
    open_dashboard_when_ready(host, port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
