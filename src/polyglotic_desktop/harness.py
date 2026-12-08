"""Checkout-only compatibility entry for the developer desktop harness.

The implementation lives outside shipping source in :mod:`tools.desktop_harness`.
Keep this module so the documented ``python -m polyglotic_desktop.harness`` command
continues to work from a source checkout.
"""

from tools.desktop_harness import main

if __name__ == "__main__":
    main()
