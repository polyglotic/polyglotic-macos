"""Check shell startup, wiring and shutdown order."""

import pytest

# Keep the child exit code and missing output path in pytest's failure report.
pytest.register_assert_rewrite(f"{__name__}.offscreen")
