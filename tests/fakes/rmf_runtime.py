"""Helpers for the Open-RMF runtime tests: load the bundled scripts and write generated files."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.generate import generate
from doctor_ros.fleet.maps import load_map
from fakes.fleet import fixture_map, fixture_profile

DATA = Path(__file__).resolve().parents[2] / "src" / "doctor_ros" / "data"


def load_script(name: str, module_name: str) -> ModuleType:
    """Import a bundled script by path, as a user would run it from the output folder."""

    spec = importlib.util.spec_from_file_location(module_name, DATA / name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def generated_files(runners=None) -> dict[str, bytes]:
    profile, issues = apply_defaults(fixture_profile())
    assert issues == ()
    text, image = fixture_map()
    return generate(profile, {"L1": load_map(text, image)}, {"L1": image}, runners)


def write_generated(root: Path, runners=None) -> Path:
    for name, content in generated_files(runners).items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return root
