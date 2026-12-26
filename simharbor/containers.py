"""Optional local Linux processes. No project, host home or container socket is mounted."""

import re
import shutil
import subprocess
import uuid

from .common import home, mkdir, run
from .errors import Failure, require
from .host import ROOT

TAG = "simharbor:local"


def build():
    if not shutil.which("docker"):
        raise Failure("DOCKER_MISSING", "Start a local Docker engine or omit --docker.", 3)
    log = mkdir(home()) / "docker-build.log"
    try:
        run(["docker", "build", "--tag", TAG, "."], cwd=ROOT, timeout=1800, log=log)
    except Failure as exc:
        raise Failure(
            "IMAGE_BUILD_FAILED",
            "The local Docker build exceeded 30 minutes. Check the registry connection and retry."
            if exc.code == "TIMEOUT"
            else "The local Docker build failed. Check the engine and build log.",
            3,
            reason=exc.code,
            log=str(log),
        ) from exc


def validate_image(image):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:@_-]{0,254}", image), "Docker image")


def command(*, image=None, port=None):
    """The ID is generated locally, used only for cleanup on an interrupted CLI."""
    if image:
        validate_image(image)
    else:
        build()
    name = "simharbor-" + uuid.uuid4().hex
    args = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--pull=never",
        "--name",
        name,
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=32m",
        "--user",
        "65532:65532",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=80",
        "--memory=384m",
        "--cpus=1",
        "--init",
    ]
    if port is None:
        args.extend(["--network=none", image or TAG])
        if not image:
            args.append("example")
    else:
        args.extend(["--publish", f"127.0.0.1:{port}:8080", TAG, "gateway"])
    return name, args


def cleanup(name):
    if name and shutil.which("docker"):
        try:
            subprocess.run(
                ["docker", "rm", "--force", name],
                timeout=15,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
