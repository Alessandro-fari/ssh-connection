"""
Switch for the tests that open real windows (Tk popups and dialogs, visible
consoles). They steal the focus and make the machine unusable while they run,
and they are timing-sensitive when someone else is typing, so by default only
the logic tests run.

    py tests/test_groups.py            logic only: nothing is shown
    py tests/test_groups.py --gui      also the tests that open windows
    SSHCM_GUI_TESTS=1 py tests/...     same, from the environment
"""

import os
import sys

ENABLED = "--gui" in sys.argv or os.environ.get("SSHCM_GUI_TESTS") == "1"


def run(fn, *args):
    """Run `fn` (a test that opens windows) only when GUI tests are enabled."""
    if ENABLED:
        return fn(*args)
    script = os.path.basename(sys.argv[0]) or "<test>"
    print(f"\n  --  skipped {fn.__name__}: it opens windows (py tests/{script} --gui)")
    return None
