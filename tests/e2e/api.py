"""The real API. Totals are normally given again for 30 seconds; here each one is added up afresh, to check every step."""
from app.main import app
from app.routes import public

__all__ = ["app"]
assert public.KEEP
public.KEEP = 0
