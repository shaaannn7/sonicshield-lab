"""Optional local-only FastAPI web dashboard for SonicShield Lab."""

from __future__ import annotations

from sonicshield_lab.web.service import DashboardEngine, is_loopback_host

__all__ = ["DashboardEngine", "is_loopback_host"]
