"""Deterministic status provider for foundation commands outside F0-F3."""

from __future__ import annotations

from doctor_ros.domain.models import ScopeStatus


class ScopeStatusProvider:
    """Return the stable status used by verify, fleet-config, and deploy."""

    STATUS = "out_of_scope_for_current_spec"
    MESSAGE = "Feature behavior is outside the current foundation scope."

    def status(self, command: str | None = None) -> ScopeStatus:
        # ``command`` is intentionally ignored.  Keeping one status and message
        # makes repeated calls deterministic and prevents an out-of-scope
        # command from accidentally claiming implementation completeness.
        return ScopeStatus(status=self.STATUS, message=self.MESSAGE)


__all__ = ["ScopeStatusProvider"]
