"""Entry point. One executable plays three parts:

    Freefall.exe                       the app (tray, window, push to talk)
    Freefall.exe --brain-serve ...     the brain (`freefall serve`), started by the app
    Freefall.exe --speech-model ...    on-PC voice model install/status/remove
"""

from __future__ import annotations

import sys


def run(argv: list[str]) -> int:
    if argv and argv[0] == "--brain-serve":
        from freefall.cli import main as brain  # noqa: PLC0415

        return brain(["serve", *argv[1:]])
    if argv and argv[0] == "--speech-model":
        from freefall.cli import main as brain  # noqa: PLC0415

        return brain(["speech-model", *argv[1:]])
    try:
        from .app import main  # noqa: PLC0415

        return main(argv)
    except Exception:  # noqa: BLE001 (a crash must leave a trace, not vanish)
        import traceback  # noqa: PLC0415

        from .settings import log_dir  # noqa: PLC0415
        from .winsys import message  # noqa: PLC0415

        text = traceback.format_exc()
        path = log_dir() / "app-crash.log"
        try:
            path.write_text(text, encoding="utf-8")
        except OSError:
            pass
        message(f"Freefall couldn't start.\n\n{text.strip().splitlines()[-1]}\n\nDetails: {path}", error=True)
        return 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
