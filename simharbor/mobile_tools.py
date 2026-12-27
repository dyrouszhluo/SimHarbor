"""Operator-selected native tools. The checkout always supplies code and build recipes."""

import os
from pathlib import Path

from .errors import Failure, require

DEFAULT = Path(__file__).resolve().parents[1] / ".tools"


def directory():
    value = os.getenv("SIMHARBOR_MOBILE_TOOLS")
    if not value:
        return DEFAULT
    root = Path(value)
    require(
        root.is_absolute() and root.parent != root and ".." not in root.parts and value.isprintable(),
        "SIMHARBOR_MOBILE_TOOLS (use an absolute directory without '..')",
    )
    return root


def gradle_home():
    return os.getenv("GRADLE_USER_HOME") or str(directory() / "android/gradle-home")


def maven():
    return directory() / "android/offline-maven"


def harmony_roots():
    """Both layouts can live outside the checkout and the coordinator's state."""
    base = directory()
    return (base / "harmony", base / "harmony-6.1.1")


if __name__ == "__main__":
    # The shell installers use the very same destination as the workers.
    try:
        print(directory())
    except Failure as exc:
        raise SystemExit(str(exc)) from None
