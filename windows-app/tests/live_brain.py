"""The real brain with a scripted live model for the Windows app tests.

Same as clients/scripts/fake_brain.py, but the fake live model's script
draws on screen and answers (the stock script clicks macOS search fields the
Windows fake app does not have). Prints `PORT <n>`, serves until stdin closes.
"""

import asyncio
import sys
from pathlib import Path

import freefall.live.fake as fake

fake.FIXTURE_SCRIPT[:] = [
    [
        ("draw", {"lines": ['circle 200 150 30 "Settings is here" @s1', 'arrow 100 300 190 160']}),
        ("say", {"text": "Settings is the gear at the top."}),
    ],
]

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "clients" / "scripts"))
import fake_brain  # noqa: E402

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="fake:demo")
    ap.add_argument("--data-dir", required=True)
    asyncio.run(fake_brain.main(ap.parse_args()))
