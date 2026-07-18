from __future__ import annotations

import os
import sys
from pathlib import Path
from threading import Thread


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from make_me_rich.cli import build_parser, main as cli_main  # noqa: E402
from scripts.open_dashboard import open_dashboard_when_ready  # noqa: E402


def browser_opening_enabled() -> bool:
    return os.getenv("MMR_OPEN_BROWSER", "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }


def _open_browser_safely(host: str, port: int) -> None:
    try:
        open_dashboard_when_ready(host, port)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(effective_argv)
    if args.command != "run":
        raise ValueError("launch_app.py는 통합 run 명령만 실행할 수 있습니다.")

    if browser_opening_enabled():
        Thread(
            target=_open_browser_safely,
            args=(args.host, args.port),
            name="make-me-rich-browser-opener",
            daemon=True,
        ).start()
    return cli_main(effective_argv)


if __name__ == "__main__":
    raise SystemExit(main())
