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
    from .app import main  # noqa: PLC0415

    return main(argv)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
