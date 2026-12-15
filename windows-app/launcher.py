"""PyInstaller entry: the same as `python -m freefall_win`."""
import sys

from freefall_win.__main__ import run

sys.exit(run(sys.argv[1:]))
