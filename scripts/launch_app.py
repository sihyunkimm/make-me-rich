from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from make_me_rich.cli import build_parser, main as cli_main  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(effective_argv)
    if args.command != "run":
        raise ValueError("launch_app.py는 통합 run 명령만 실행할 수 있습니다.")

    return cli_main(effective_argv)


if __name__ == "__main__":
    raise SystemExit(main())
