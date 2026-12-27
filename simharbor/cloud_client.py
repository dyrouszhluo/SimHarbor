"""Small HTTP client for revision-bound work. No redirects, environment proxies or URL tokens."""

import base64
import hashlib
import http.client
import os
import re
import stat
import time
import urllib.parse
from pathlib import Path

from . import workspace_store as store
from .cloud_access import TOKEN, revision
from .cloud_jobs import DIGEST
from .common import atomic, encode, new_directory, parse_json
from .errors import Failure, require

MAX_JSON = 48 << 20


def load_profile(path):
    path = Path(path).expanduser()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as src:
            info = os.fstat(fd)
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o077
                and info.st_size <= 256 << 10,
                "private profile owned by this user (chmod 600)",
            )
            profile = parse_json(src.read((256 << 10) + 1))
    except OSError as exc:
        raise Failure(
            "PROFILE_MISSING", "Cannot read connection profile. Check the path or start the local cloud.", 3
        ) from exc
    require(type(profile) is dict, "connection profile")
    return profile


def write_profile(path, profile, *, exclusive=True):
    path = Path(path).expanduser().absolute()
    atomic(path, (encode(profile) + "\n").encode(), exclusive=exclusive)
    return {k: v for k, v in profile.items() if k not in ("token", "url")}


def endpoint(url):
    require(
        isinstance(url, str) and len(url) < 2048 and all(c.isprintable() and not c.isspace() for c in url),
        "service URL",
    )
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise Failure("INVALID_ARGUMENT", "Invalid service URL.") from exc
    require(
        host
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
        and parts.username is None
        and parts.password is None
        and port != 0
        and re.fullmatch(r"[a-z0-9.:-]+", host),
        "service origin",
    )
    private_host = host == "coordinator" and port == 8080 and os.environ.get("SIMHARBOR_INSPECT_ONLY") == "1"
    require(
        parts.scheme == "https" or (parts.scheme == "http" and (host in ("127.0.0.1", "::1") or private_host)),
        "HTTPS or a local SimHarbor endpoint",
    )
    return parts.scheme, host, port


def _checksum(data):
    return hashlib.sha256(data).hexdigest()


def _verify(data, digest, size=None):
    if not isinstance(data, bytes) or _checksum(data) != digest or (size is not None and len(data) != size):
        raise Failure("CORRUPT_OBJECT", "Transferred content failed verification.", 3)
    return data


def validate_manifest(data, name, at):
    require(isinstance(data, dict) and data.get("name") == name, "matching workspace")
    rev = revision(data.get("revision"))
    require(at is None or rev == at, "matching revision")
    files = data.get("files")
    require(isinstance(files, dict), "file manifest")
    for record in files.values():
        require(
            type(record) is list
            and len(record) == 3
            and isinstance(record[0], str)
            and DIGEST.fullmatch(record[0])
            and type(record[1]) is int
            and 0 <= record[1] <= store.FILE_LIMIT
            and type(record[2]) is bool,
            "valid object reference",
        )
    store.check_tree(files)
    return data


def publication(entries):
    """Build the exact Workspace manifest and content map without contacting a coordinator."""
    objects, files = {}, {}
    for key, body, mode in entries:
        require(key not in files, "distinct workspace file names")
        if len(body) <= 256 << 10 and b'"token"' in body and b'"url"' in body:
            try:
                value = parse_json(body)
            except Failure:
                value = None
            if (
                isinstance(value, dict)
                and value.get("role") in ("worker", "owner", "agent")
                and isinstance(value.get("token"), str)
                and TOKEN.fullmatch(value["token"])
            ):
                raise Failure(
                    "PRIVATE_PROFILE", "Move the SimHarbor profile outside the project or exclude it.", 3
                )
        digest = _checksum(body)
        objects[digest] = body
        files[key] = [digest, len(body), bool(mode)]
    store.check_tree(files)
    return files, objects


class Client:
    def __init__(self, profile, *, timeout=60):
        self.profile = profile
        self.scheme, self.host, self.port = endpoint(profile["url"]) if "url" in profile else endpoint(None)
        require(isinstance(profile.get("token"), str) and TOKEN.fullmatch(profile["token"]), "credential")
        self.timeout = timeout

    def request(self, path, body, *, binary=False):
        require(len(body) <= MAX_JSON, "request size")
        conn_type = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        connection = conn_type(self.host, self.port, timeout=self.timeout)
        try:
            headers = {
                "Authorization": "Bearer " + self.profile["token"],
                "Content-Type": "application/octet-stream"
                if path.startswith("/v1/objects/")
                else "application/json",
            }
            connection.request("POST", path, body, headers)
            reply = connection.getresponse()
            if reply.status >= 500:
                raise Failure(
                    "REMOTE_UNAVAILABLE", "Workspace service is unavailable. Check job status before retrying.", 3
                )
            if 300 <= reply.status < 400:
                raise Failure("REMOTE_PROTOCOL", "Redirects are not supported.", 3)
            limit = store.FILE_LIMIT if binary and reply.status == 200 else 16 << 20
            raw = reply.read(limit + 1)
            require(len(raw) <= limit and reply.length in (0, None), "bounded complete response")
            if binary and reply.status == 200:
                require(reply.getheader("Content-Type") == "application/octet-stream", "binary result")
                return raw
            info = parse_json(raw)
            require(type(info) is dict, "server reply")
            if info.get("ok") is True and reply.status == 200 and "data" in info:
                return info["data"]
            err = info.get("error")
            require(
                isinstance(err, dict)
                and isinstance(err.get("code"), str)
                and isinstance(err.get("message"), str),
                "error envelope",
            )
            details = {k: v for k, v in err.items() if k not in {"code", "message", "exit_code"}}
            raise Failure(err["code"], err["message"], info.get("exitCode", 3), **details)
        except (OSError, http.client.HTTPException) as exc:
            raise Failure(
                "REMOTE_UNAVAILABLE", "Cannot reach the workspace service. Check status before retrying.", 3
            ) from exc
        finally:
            connection.close()

    def call(self, op, **args):
        client = self
        if op == "worker.progress" and self.profile.get("role") == "worker":
            client = Client(self.profile, timeout=min(self.timeout, 2))
        if op == "worker.heartbeat" and self.profile.get("role") == "worker":
            # A stalled renewal must leave time for another try before expiry.
            client = Client(self.profile, timeout=min(self.timeout, self.profile["leaseSeconds"] / 3))
        return client.request("/v1/rpc", encode({"op": op, "args": args}).encode())

    def put_blob(self, digest, raw):
        _verify(raw, digest)
        return self.request("/v1/objects/" + digest, raw)

    def get_blob(self, digest, **scope):
        op = "worker.object" if "lease" in scope else "workspace.object"
        raw = self.request(
            "/v1/rpc", encode({"op": op, "args": dict(scope, digest=digest)}).encode(), binary=True
        )
        return _verify(raw, digest)

    def artifact(self, job_id, key):
        info = self.call("job.result", jobId=job_id)
        record = info["artifacts"].get(key)
        if record is None:
            raise Failure("ARTIFACT_MISSING", "No matching job artifact.", 3)
        msg = {"op": "job.artifact", "args": {"jobId": job_id, "path": key}}
        return _verify(
            self.request("/v1/rpc", encode(msg).encode(), binary=True), record["sha256"], record["bytes"]
        )

    def publish(self, name, entries, *, base=None, note="Imported project"):
        files, objects = publication(entries)
        sizes = {d: len(v) for d, v in objects.items()}
        missing = self.call("workspace.missing", objects=sizes)["missing"]
        require(
            isinstance(missing, list)
            and all(isinstance(k, str) and k in sizes for k in missing)
            and len(set(missing)) == len(missing),
            "known objects",
        )
        for digest in missing:
            self.put_blob(digest, objects[digest])
        result = self.call("workspace.create", name=name, files=files, base=base, note=note)
        return {
            **result,
            "uploadedBytes": sum(sizes[d] for d in missing),
            "uploadedObjects": len(missing),
            "reusedObjects": len(objects) - len(missing),
        }

    def upload(self, name, project, *, exclude=(), **options):
        root = Path(project).expanduser().resolve(strict=True)
        require(root.is_dir(), "project directory")
        store.check_project_location(root)
        return self.publish(name, store.scan(root, exclude), **options)

    def fetch(self, name, at=None, *, job_id=None, lease=None):
        if job_id is None:
            scope = {"name": name, "at": at}
            manifest = self.call("workspace.manifest", **scope)
        else:
            scope = {"jobId": job_id, "lease": lease}
            manifest = self.call("worker.manifest", **scope)
        data = validate_manifest(manifest, name, at)
        if job_id is None:
            scope["at"] = data["revision"]
        blobs = {}
        for digest, size, _ in data["files"].values():
            if digest not in blobs:
                blobs[digest] = self.get_blob(digest, **scope)
            require(len(blobs[digest]) == size, "matching object size")
        return {**data, "blobs": blobs}

    def checkout(self, name, dest, at=None, **scope):
        dest = Path(dest).expanduser().absolute()
        if not scope:
            store.check_project_location(dest.resolve())
        with new_directory(dest) as stage:
            data = self.fetch(name, at, **scope)
            for path, (digest, _, executable) in data["files"].items():
                path = stage / path
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(data["blobs"][digest])
                path.chmod(0o700 if executable else 0o600)
        return {
            "name": name,
            "revision": data["revision"],
            "files": len(data["files"]),
            "downloadedBytes": sum(map(len, data["blobs"].values())),
            **({"paths": tuple(data["files"])} if scope.get("job_id") else {}),
        }

    def checkout_job(self, job, dest):
        return self.checkout(job["name"], dest, job["revision"], job_id=job["jobId"], lease=job["lease"])

    def finish(self, job, report, artifacts):
        return self.call(
            "worker.finish",
            jobId=job["jobId"],
            lease=job["lease"],
            report=report,
            artifacts={k: base64.b64encode(v).decode("ascii") for k, v in artifacts.items()},
        )

    def wait(self, job_id, timeout=300):
        end = time.monotonic() + timeout
        while True:
            job = self.call("job.get", jobId=job_id)
            if job["phase"] not in ("queued", "running"):
                return job
            if time.monotonic() >= end:
                raise Failure("WAIT_TIMEOUT", "Job is still pending. Inspect it again later.", 3, jobId=job_id)
            time.sleep(min(0.4, max(0, end - time.monotonic())))
