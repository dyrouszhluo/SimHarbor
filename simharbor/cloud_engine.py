"""Select one local Docker daemon for a deployment, including legacy Lima installations."""

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .cloud_client import load_profile
from .common import run
from .errors import Failure, require

DAEMON_ID = r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,255}"


@dataclass(frozen=True)
class Engine:
    kind: str
    identity: Optional[str] = None
    root: Optional[Path] = None
    tools: Optional[Path] = None


def _mismatch():
    return Failure(
        "ENGINE_MISMATCH",
        "This installation belongs to another Docker engine. Restore the original engine selection or "
        "use a new SIMHARBOR_CLOUD_HOME for a separate installation.",
        3,
    )


def _cached(path):
    return all(
        (path / item).is_file() and os.access(path / item, os.X_OK)
        for item in ("bin/limactl", "bin/docker", "docker-config/cli-plugins/docker-buildx")
    )


def select(home, checkout):
    """Static selection. Do not read the owner credential or run Docker during doctor."""
    record = home / "engine.json"
    saved = load_profile(record) if record.exists() or record.is_symlink() else None
    if saved is not None:
        require(
            saved.get("kind") in ("docker", "lima")
            and isinstance(saved.get("id"), str)
            and re.fullmatch(DAEMON_ID, saved["id"]),
            "local engine record",
        )
    default = "lima" if sys.platform == "darwin" else "docker"
    kind = os.getenv("SIMHARBOR_CLOUD_ENGINE") or (saved["kind"] if saved else default)
    if saved and saved["kind"] != kind:
        raise _mismatch()
    require(kind == "docker" or (kind == "lima" and sys.platform == "darwin"), "local Docker or macOS Lima")
    identity = saved["id"] if saved else None
    if kind == "docker":
        return Engine(kind, identity)

    preferred = os.getenv("SIMHARBOR_ENGINE_HOME")
    root = Path(preferred).expanduser().resolve() if preferred else home
    if saved:
        require(isinstance(saved.get("root"), str) and Path(saved["root"]).is_absolute(), "Lima root")
        if preferred and root != Path(saved["root"]):
            raise _mismatch()
        root = Path(saved["root"])
    elif not preferred and (home / "owner.json").is_file():
        # Only pre-binding installations may have implicitly borrowed a lab VM.
        candidates = (home, Path.home() / ".simharbor-touchrig", Path.home() / ".simharbor")
        root = next((p for p in candidates if (p / "lima/harbor/lima.yaml").is_file()), home).resolve()
    tools = root / "engine-tools"
    legacy = checkout / ".tools/engine"
    if not _cached(tools) and _cached(legacy):
        tools = legacy
    return Engine(kind, identity, root, tools)


def _local_endpoint():
    # Context selection has precedence over DOCKER_HOST. Inspect local metadata
    # before the first daemon request. Freeze the result for subsequent calls.
    host = os.getenv("DOCKER_HOST")
    if os.getenv("DOCKER_CONTEXT") or not host:
        host = run(
            ["docker", "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}'],
            env={"DOCKER_HOST": ""},
            check=False,
        )
    if not host or not host.startswith("unix:///") or not host.isprintable():
        raise Failure("LOCAL_DOCKER_REQUIRED", "Select a local Docker context with a Unix socket.", 3)
    return host


def connect(config, checkout, *, start, existing):
    if config.kind == "docker":
        endpoint = _local_endpoint()
    else:
        lima = config.root / "lima"
        if (existing or config.identity or not start) and not (lima / "harbor/lima.yaml").is_file():
            raise Failure(
                "ENGINE_MISSING",
                "Lima VM not found. Check SIMHARBOR_ENGINE_HOME and SIMHARBOR_CLOUD_ENGINE.",
                3,
            )
        endpoint = "unix://" + str(lima / "harbor/sock/docker.sock")
        os.environ.update(
            SIMHARBOR_ENGINE_HOME=str(config.root),
            SIMHARBOR_ENGINE_TOOLS=str(config.tools),
            LIMA_HOME=str(lima),
            DOCKER_CONFIG=str(config.tools / "docker-config"),
            PATH=str(config.tools / "bin") + os.pathsep + os.environ.get("PATH", ""),
        )

    for key in (
        "DOCKER_CONTEXT",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS",
        "DOCKER_TLS_VERIFY",
        "BUILDKIT_HOST",
        "BUILDX_BUILDER",
    ):
        os.environ.pop(key, None)
    os.environ.update(DOCKER_HOST=endpoint, SIMHARBOR_CLOUD_ENGINE=config.kind)
    if config.kind == "lima" and start:
        run([checkout / "scripts/isolated", "start"], timeout=2100)
    identity = run(["docker", "info", "--format", "{{.ID}}"])
    require(re.fullmatch(DAEMON_ID, identity), "Docker daemon ID")
    if config.identity and identity != config.identity:
        raise _mismatch()
    record = {"kind": config.kind, "id": identity}
    if config.root:
        record["root"] = str(config.root)
    return record
