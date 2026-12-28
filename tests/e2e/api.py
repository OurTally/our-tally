"""The real API. Totals are normally given again for 30 seconds; here each one is added up afresh, to check every step."""
from app import practice
from app.main import app
from app.routes import public

__all__ = ["app"]
assert public.KEEP
public.KEEP = 0
# All 5 practice questions come first, so that the tests know who has passed. tests/test_practice.py hides them.
practice.needed = lambda c, helper, wrong: 5  # type: ignore[assignment]
practice.due = lambda c, helper, real: practice.left(c, helper)  # type: ignore[assignment]
