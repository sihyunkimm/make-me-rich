from __future__ import annotations

import socket
import sys
import time
import webbrowser


def wait_until_ready(host: str, port: int, attempts: int = 40) -> None:
    for _ in range(attempts):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.5)


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    try:
        port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
    except ValueError:
        port = 8765
    wait_until_ready(host, port)
    webbrowser.open(f"http://{host}:{port}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
