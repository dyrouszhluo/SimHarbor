"""Optional local Linux processes. No project, host home or container socket is mounted."""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from .common import home, mkdir, parse_json, run, write_json
from .errors import Failure, require
from .host import ROOT

TAG = "simharbor:local"
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")


def source_key(root):
    """Match the explicit allowlist in this repository's .dockerignore. Unknown rules disable reuse."""
    policy = root / ".dockerignore"
    rules = policy.read_text().splitlines()
    if not rules or rules[0] != "**":
        return None
    files = {policy}
    for rule in rules[1:]:
        if not re.fullmatch(r"![\w./-]+(?:/\*\*)?", rule):
            return None
        name = rule[1:].removesuffix("/**")
        if name.startswith("/") or ".." in name.split("/"):
            return None
        path = root / name
        if path.is_symlink() or not path.exists():
            return None
        if rule.endswith("/**"):
            files.update(path.rglob("*"))
        else:
            files.add(path)
    digest = hashlib.sha256(os.getenv("DOCKER_DEFAULT_PLATFORM", "").encode())
    for path in sorted(files):
        if path.is_symlink():
            return None
        digest.update(b"\0" + path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(str(path.stat().st_mode).encode())
        if path.is_file():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def cached(file, key):
    if not key or not file.is_file() or file.is_symlink():
        return None
    try:
        receipt = parse_json(file.read_bytes())
        if not isinstance(receipt, dict) or receipt.get("inputs") != key:
            return None
        identifier = receipt.get("image")
        if type(identifier) is str and IMAGE_ID.fullmatch(identifier):
            present = run(
                ["docker", "image", "inspect", "--format", "{{.Id}}", identifier], check=False, timeout=10
            )
            if present == identifier:
                return identifier
    except (OSError, Failure):
        pass
    return None


def build():
    if not shutil.which("docker"):
        raise Failure("DOCKER_MISSING", "Start a local Docker engine or omit --docker.", 3)
    log = mkdir(home()) / "docker-build.log"
    receipt = home() / "docker-image.json"
    key = source_key(ROOT)
    image = cached(receipt, key)
    if image:
        return image
    try:
        with tempfile.TemporaryDirectory(prefix="image-", dir=home()) as folder:
            iid = Path(folder) / "image.id"
            run(["docker", "build", "--iidfile", iid, "--tag", TAG, "."], cwd=ROOT, timeout=1800, log=log)
            image = iid.read_text().strip()
            require(IMAGE_ID.fullmatch(image), "Docker image ID")
            if key and key == source_key(ROOT):
                write_json(receipt, {"inputs": key, "image": image})
            # Another checkout may have already reused the mutable tag.
            return image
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


def command(*, image=None, port=None, workspace_size=None):
    """The ID is generated locally, used only for cleanup on an interrupted CLI."""
    require(workspace_size in (None, "small", "medium"), "workspace size")
    require(workspace_size is None or (image is None and port is None), "isolated workspace")
    if image:
        require(port is None, "custom image only for a driver")
        validate_image(image)
    selected = image or build()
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
        "--memory=1g" if workspace_size == "medium" else "--memory=384m",
        "--cpus=2" if workspace_size == "medium" else "--cpus=1",
        "--init",
    ]
    if port is None:
        if workspace_size:
            args.extend(["--tmpfs", "/workspace:rw,exec,nosuid,nodev,size=256m,uid=65532,gid=65532,mode=0700"])
        args.extend(["--network=none", selected])
        if not image:
            args.append("workspace" if workspace_size else "example")
    else:
        args.extend(["--publish", f"127.0.0.1:{port}:8080", selected, "gateway"])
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
