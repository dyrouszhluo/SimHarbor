"""Local simulation of a private deployment. The host alone controls Docker."""

import concurrent.futures
import hashlib
import os
import re
import stat
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from . import cloud_access, cloud_engine
from .cloud_client import Client, load_profile, write_profile
from .common import encode, locked, mkdir, parse_json, run
from .errors import Failure, require

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = (
    "__init__",
    "common",
    "errors",
    "devices",
    "workspace",
    "workspace_store",
    "cloud_image",
    "cloud_server",
    "cloud_dispatch",
    "cloud_store",
    "cloud_queue",
    "cloud_access",
    "cloud_backup",
    "cloud_client",
    "cloud_inspect",
    "cloud_jobs",
    "cloud_worker",
    "cloud_runners",
)
LABEL = "io.simharbor.cloud"
INTERNAL = "http://coordinator:8080"
DEFAULT_PORT = 7429
MAX_WORKERS = 8


def directory():
    return Path(os.getenv("SIMHARBOR_CLOUD_HOME", "~/.simharbor-cloud")).expanduser().resolve()


def owner_file():
    return directory() / "owner.json"


def engine_config():
    return cloud_engine.select(directory(), ROOT)


def engine(*, start=True):
    """Configure Docker. Return a new pin only when the installation is unbound."""
    config = engine_config()
    record = cloud_engine.connect(config, ROOT, start=start, existing=owner_file().is_file())
    return None if config.identity else record


def _check_owner(cluster):
    pin = load_profile(directory() / "engine.json")
    expected = pin.get("cluster", pin.get("pendingVolume"))
    if owner_file().is_file():
        mismatch = expected is not None and expected != cluster.key
    else:
        mismatch = "cluster" in pin
    if mismatch:
        raise Failure("OWNER_MISMATCH", "Restore the original owner.json or use a new SIMHARBOR_CLOUD_HOME.", 3)
    return pin


def _bind(cluster, *, start=True):
    new_pin = engine(start=start)
    cluster.pin = new_pin or _check_owner(cluster)
    if not owner_file().is_file():
        cluster.pin["pendingVolume"] = cluster.key
    elif new_pin:
        # A legacy owner must prove this is the original data volume before
        # pinning a daemon, creating resources, or stopping anything.
        if not cluster._inspect("volume", cluster.data):
            raise Failure(
                "ENGINE_MISMATCH",
                "No matching deployment volume on this engine. Select the original Docker context or Lima root.",
                3,
            )
        cluster.pin["cluster"] = cluster.key
    else:
        return
    write_profile(directory() / "engine.json", cluster.pin, exclusive=bool(new_pin))


def _docker(*args, **kwargs):
    return run(["docker", *args], **kwargs)


def build():
    # Never send a project, .git, .tools or owner credentials to a build context.
    inputs = {"Dockerfile": (ROOT / "deploy/cloud.Dockerfile").read_bytes()}
    for module in PAYLOAD:
        key = f"simharbor/{module}.py"
        inputs[key] = (ROOT / key).read_bytes()
    content = hashlib.sha256()
    for key, body in inputs.items():
        content.update(key.encode() + b"\0" + hashlib.sha256(body).digest())
    tag = "simharbor-cloud:" + content.hexdigest()[:20]
    found = _docker("image", "inspect", "--format", "{{.Id}}", tag, check=False)
    if found and re.fullmatch("sha256:[0-9a-f]{64}", found):
        return found
    with tempfile.TemporaryDirectory(prefix="build-", dir=directory()) as directory_name:
        temp = Path(directory_name)
        context = mkdir(temp / "context")
        mkdir(context / "simharbor")
        for key, body in inputs.items():
            (context / key).write_bytes(body)
        _docker(
            "build",
            "--iidfile",
            temp / "iid",
            "-t",
            tag,
            ".",
            cwd=context,
            timeout=1800,
            log=directory() / "build.log",
        )
        image = (temp / "iid").read_text().strip()
        require(re.fullmatch("sha256:[0-9a-f]{64}", image), "image ID")
        return image


def _profile(port):
    return {
        "role": "owner",
        "cluster": uuid.uuid4().hex[:12],
        "token": cloud_access.token(),
        "url": f"http://127.0.0.1:{port or DEFAULT_PORT}",
    }


def _config(port, create):
    folder = mkdir(directory())
    require(
        folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077,
        "private cloud home (chmod 700)",
    )
    file = owner_file()
    if create and not file.exists() and not file.is_symlink():
        from .gateway import check_port

        # Reject an occupied port before binding a new installation to it.
        # Cluster.up checks again just before starting the coordinator.
        check_port(port or DEFAULT_PORT)
        return Client(_profile(port))
    owner = load_profile(file)
    require(
        owner.get("role") == "owner" and re.fullmatch("[a-f0-9]{12}", owner.get("cluster", "")),
        "local installation",
    )
    api = Client(owner)
    require(
        api.host == "127.0.0.1" and api.port and (port is None or port == api.port),
        "the configured loopback port (use another SIMHARBOR_CLOUD_HOME for a second lab)",
    )
    return api


class Cluster:
    def __init__(self, client):
        self.client = client
        self.key = client.profile["cluster"]
        self.label = f"{LABEL}={self.key}"
        self.prefix = "simharbor-cloud-" + self.key
        self.server = self.prefix + "-api"
        self.net = self.prefix + "-net"
        self.front = self.prefix + "-front"
        self.data = self.prefix + "-data"
        self.image = None
        self.pin = {}

    def _inspect(self, kind, name):
        field = ".Config.Labels" if kind == "container" else ".Labels"
        raw = _docker(kind, "inspect", "--format", "{{json " + field + "}}", name, check=False)
        if raw is None:
            return False
        if (parse_json(raw) or {}).get(LABEL) != self.key:
            raise Failure("FOREIGN_RESOURCE", "Refusing to manage an unrelated Docker resource.", 3)
        return True

    def _volume(self, name):
        if not self._inspect("volume", name):
            _docker("volume", "create", "--label", self.label, name)
        require(self._inspect("volume", name), "owned volume")

    def _remove(self, name):
        if self._inspect("container", name):
            _docker("stop", "-t", "15", name)
            _docker("rm", name)

    def _running(self, name):
        if not self._inspect("container", name):
            return False
        current = _docker("inspect", "--format", "{{.State.Running}} {{.Image}}", name)
        return current == "true " + self.image

    def _command(self, mode, volume, target, *, name=None):
        background = name is not None
        opts = [
            "run",
            "--init",
            "--pull=never",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=96",
            "--label",
            self.label,
            "--user=65532:65532",
            "--memory=640m" if mode in ("serve", "backup", "restore") else "--memory=384m",
            "--tmpfs=/tmp:rw,nosuid,noexec,nodev,size=160m,mode=1777",
            "--mount",
            f"type=volume,src={volume},dst=/{target}" + (",readonly" if mode == "worker" else ""),
        ]
        if background:
            opts += ["-d", "--name", name, "--network", self.net, "--restart=unless-stopped"]
        else:
            opts += ["-i", "--rm", "--network=none", "--log-driver=none"]
        if mode == "serve":
            opts += ["--network-alias=coordinator", "--publish", f"127.0.0.1:{self.client.port}:8080"]
        return [*opts, self.image, mode]

    def _run(self, mode, volume, target, *, name=None, stdin=None):
        _docker(*self._command(mode, volume, target, name=name), stdin=stdin)

    def archive(self, mode, file):
        # Stream bytes through Docker's stdio. Do not expose a host path, secret
        # or the archive body in a command line, Docker log or error message.
        options = (
            {"input": self.client.profile["token"].encode(), "stdout": file}
            if mode == "backup"
            else {"stdin": file, "stdout": subprocess.PIPE}
        )
        command = ["docker", *self._command(mode, self.data, "data")]
        try:
            result = subprocess.run(command, stderr=subprocess.PIPE, timeout=1800, **options)
        except subprocess.TimeoutExpired as exc:
            raise Failure("TIMEOUT", "Backup or restore exceeded 30 minutes.", 4) from exc
        if result.returncode:
            code = result.stderr.strip()
            if code in (b"CORRUPT_OBJECT", b"INVALID_BACKUP", b"AUTH_FAILED", b"STATE_IO", b"ALREADY_EXISTS"):
                raise Failure(code.decode(), "The Workspace transfer could not be verified.", 3)
            raise Failure("TRANSFER_FAILED", "Check Docker status, disk capacity and the backup file.", 4)
        if mode == "restore":
            return parse_json(result.stdout)

    def _ready(self):
        deadline = time.monotonic() + 30
        probe = Client(self.client.profile, timeout=2)
        while True:
            try:
                require(probe.call("auth.me")["role"] == "owner", "coordinator identity")
                return
            except Failure as exc:
                if exc.code != "REMOTE_UNAVAILABLE" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.3)

    def _workers(self):
        names = _docker("ps", "-a", "--filter", "label=" + self.label, "--format", "{{.Names}}").splitlines()
        return {int(n.rsplit("-", 1)[1]) for n in names if re.fullmatch(self.prefix + r"-inspect-[1-8]", n)}

    def _profiles(self):
        volumes = _docker("volume", "ls", "--filter", "label=" + self.label, "--format", "{{.Name}}")
        return {
            int(n.split("-")[-2])
            for n in volumes.splitlines()
            if re.fullmatch(self.prefix + r"-inspect-[1-8]-profile", n)
        }

    def _replica(self, number, enabled):
        worker = f"inspect-{number}"
        name = self.prefix + "-" + worker
        volume = name + "-profile"
        record = directory() / (worker + ".json")
        if enabled and self._running(name) and record.exists():
            cached = load_profile(record)
            if cached["expiresAt"] > time.time() + 3600:
                return
        self._remove(name)
        if record.exists():
            self.client.call("grant.revoke", grantId=load_profile(record)["grantId"])
        if not enabled:
            if self._inspect("volume", volume):
                _docker("volume", "rm", volume)
            record.unlink(missing_ok=True)
            return
        self._volume(volume)
        grant = self.client.call("grant.worker", worker=worker, kinds=["inspect"], ttl=31_536_000)
        try:
            write_profile(record, {k: grant[k] for k in ("grantId", "expiresAt")}, exclusive=False)
        except BaseException:
            self.client.call("grant.revoke", grantId=grant["grantId"])
            raise
        self._run("seed", volume, "profile", stdin=encode(dict(grant, url=INTERNAL)).encode())
        self._run("worker", volume, "profile", name=name)
        return worker

    def scale(self, count):
        require(type(count) is int and 0 <= count <= MAX_WORKERS, "0 through 8 inspection workers")
        desired = set(range(1, count + 1))
        registered = {i for i in range(1, MAX_WORKERS + 1) if (directory() / f"inspect-{i}.json").exists()}
        numbers = desired | self._workers() | registered | self._profiles()
        before = {row["worker"]: row["lastSeen"] for row in self.client.call("workers")["workers"]}
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            tasks = [pool.submit(self._replica, i, i in desired) for i in sorted(numbers)]
            restarted = {task.result() for task in tasks}
        deadline = time.monotonic() + 25
        while desired:
            rows = self.client.call("workers")["workers"]
            online = {
                r["worker"]
                for r in rows
                if r.get("online", r["lastSeen"] > time.time() - 9 or r["jobId"])
                and (r["worker"] not in restarted or r["lastSeen"] > before.get(r["worker"], 0))
            }
            if all(f"inspect-{i}" in online and self._running(self.prefix + f"-inspect-{i}") for i in desired):
                break
            if time.monotonic() >= deadline:
                raise Failure("WORKER_START", "An inspection worker did not check in.", 3)
            time.sleep(0.5)

    def change_capacity(self, count):
        if (
            not self._inspect("container", self.server)
            or _docker("inspect", "--format", "{{.State.Running}}", self.server) != "true"
        ):
            raise Failure("REMOTE_UNAVAILABLE", "Start the service with cloud up first.", 3)
        self.image = _docker("inspect", "--format", "{{.Image}}", self.server)
        self._ready()
        self.scale(count)
        return {"running": True, "workers": count}

    def up(self, count):
        from .gateway import check_port

        # Only an interrupted first launch can legitimately lack a volume.
        # An older owner without the pending flag already represents real data.
        pending = self.pin.get("pendingVolume") == self.key and "cluster" not in self.pin
        if not pending and not self._inspect("volume", self.data):
            raise Failure(
                "DATA_VOLUME_MISSING",
                "Cannot find the original data volume. Check Docker or restore a backup in a new cloud home.",
                3,
            )
        self.image = build()
        if pending:
            self._volume(self.data)
        if "cluster" not in self.pin:
            self.pin.pop("pendingVolume", None)
            self.pin["cluster"] = self.key
            write_profile(directory() / "engine.json", self.pin, exclusive=False)
        if not self._inspect("network", self.net):
            _docker("network", "create", "--internal", "--label", self.label, self.net)
        if not self._inspect("network", self.front):
            _docker("network", "create", "--label", self.label, self.front)
        if not self._running(self.server):
            self._remove(self.server)
            self._run("bootstrap", self.data, "data", stdin=self.client.profile["token"].encode())
            check_port(self.client.port)
            self._run("serve", self.data, "data", name=self.server)
        # Docker ignores published ports on a purely internal network. Give
        # only the coordinator a second interface on its own private bridge.
        networks = parse_json(_docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", self.server))
        if self.front not in networks:
            _docker("network", "connect", self.front, self.server)
        require(_docker("port", self.server, "8080/tcp") == f"127.0.0.1:{self.client.port}", "loopback binding")
        self._ready()
        self.scale(count)
        return {
            "running": True,
            "url": self.client.profile["url"],
            "workers": count,
            "volume": self.data,
            "image": self.image,
            "ownerProfile": str(owner_file()),
        }

    def down(self):
        if (
            self._inspect("container", self.server)
            and _docker("inspect", "--format", "{{.State.Running}}", self.server) == "true"
        ):
            # Revoke credentials before removing their private volumes whenever the coordinator is live.
            try:
                self.client.call("auth.me")
            except Failure as exc:
                if exc.code != "REMOTE_UNAVAILABLE":
                    raise
            else:
                self.scale(0)
        for index in self._workers():
            self._remove(self.prefix + f"-inspect-{index}")
        # If the coordinator was unavailable, keep grant IDs for revocation on the next up.
        for index in self._profiles():
            volume = self.prefix + f"-inspect-{index}-profile"
            if self._inspect("volume", volume):
                _docker("volume", "rm", volume)
        self._remove(self.server)
        if self._inspect("network", self.net):
            _docker("network", "rm", self.net)
        if self._inspect("network", self.front):
            _docker("network", "rm", self.front)
        return {"running": False, "retainedVolume": self.data}


def manage(action, port=None, workers=2):
    require(port is None or 1024 <= port <= 65535, "loopback port")
    require(type(workers) is int and 0 <= workers <= MAX_WORKERS, "0 through 8 inspection workers")
    with locked("cloud", root=directory()):
        cluster = Cluster(_config(port, action == "up"))
        _bind(cluster, start=action == "up")
        if action == "up" and not owner_file().exists():
            write_profile(owner_file(), cluster.client.profile)
        if action == "down":
            return cluster.down()
        if action == "scale":
            return cluster.change_capacity(workers)
        return cluster.up(workers)


def _digest(stream):
    digest = hashlib.sha256()
    while True:
        block = stream.read(1 << 20)
        if not block:
            return digest.hexdigest()
        digest.update(block)


def backup(destination):
    target = Path(destination).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise Failure("ALREADY_EXISTS", "Choose a new backup file.", 3)
    with locked("cloud", root=directory()):
        cluster = Cluster(_config(None, False))
        _bind(cluster)
        require(cluster._inspect("volume", cluster.data), "existing deployment volume")
        cluster.image = build()
        with tempfile.TemporaryDirectory(prefix=".backup-", dir=target.parent) as stage:
            path = Path(stage) / "snapshot"
            with path.open("x+b") as output:
                os.fchmod(output.fileno(), 0o600)
                cluster.archive("backup", output)
                os.fsync(output.fileno())
                output.seek(0)
                digest = _digest(output)
                size = output.tell()
            require(size > 0, "nonempty backup")
            os.link(path, target)
    return {"path": str(target), "bytes": size, "sha256": digest}


def restore(source, port, expected=None):
    from .gateway import check_port

    require(port is None or 1024 <= port <= 65535, "loopback port")
    with locked("cloud", root=directory()):
        if owner_file().exists() or owner_file().is_symlink():
            raise Failure("ALREADY_EXISTS", "Use a new SIMHARBOR_CLOUD_HOME for recovery.", 3)
        require(
            directory().stat().st_uid == os.getuid() and not directory().stat().st_mode & 0o077,
            "private cloud home",
        )
        profile = _profile(port)
        cluster = Cluster(Client(profile))
        check_port(cluster.client.port)
        fd = os.open(Path(source).expanduser(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            require(
                stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
                "private backup file owned by this user (chmod 600)",
            )
            digest = _digest(stream)
            if expected is not None and digest != expected:
                raise Failure("DIGEST_MISMATCH", "The backup differs from the expected SHA-256.", 3)
            stream.seek(0)
            record = engine()
            pin = record or _check_owner(cluster)
            cluster.image = build()
            require(not cluster._inspect("volume", cluster.data), "new recovery volume")
            cluster._volume(cluster.data)
            try:
                result = cluster.archive("restore", stream)
                cluster._run("bootstrap", cluster.data, "data", stdin=profile["token"].encode())
                marker = directory() / "engine.json"
                recovered = dict(pin, cluster=cluster.key)
                recovered.pop("pendingVolume", None)
                write_profile(marker, recovered, exclusive=bool(record))
                try:
                    write_profile(owner_file(), profile)
                except BaseException:
                    if not owner_file().exists():
                        if record:
                            marker.unlink()
                        else:
                            write_profile(marker, pin, exclusive=False)
                    raise
            except BaseException:
                # Only this fresh, unattached volume is eligible for cleanup.
                if not owner_file().exists() and cluster._inspect("volume", cluster.data):
                    _docker("volume", "rm", cluster.data, check=False)
                raise
        return {
            **result,
            "sha256": digest,
            "running": False,
            "url": profile["url"],
            "volume": cluster.data,
            "ownerProfile": str(owner_file()),
        }
