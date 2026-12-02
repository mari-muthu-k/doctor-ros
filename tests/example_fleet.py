"""Shared path and skip marker for tests that read the examples/hospital_fleets submodule.

The release workflow checks out without submodules, so these tests must skip when the
fleet is missing. DOCTOR_ROS_HOSPITAL_FLEET points the tests at another copy (or at a
missing folder, to check the skips).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

HOSPITAL_FLEET = Path(
    os.environ.get("DOCTOR_ROS_HOSPITAL_FLEET")
    or Path(__file__).resolve().parents[1] / "examples" / "hospital_fleets"
)
needs_hospital_fleet = pytest.mark.skipif(
    not HOSPITAL_FLEET.is_dir(), reason="examples/hospital_fleets is missing (submodule not checked out)"
)
