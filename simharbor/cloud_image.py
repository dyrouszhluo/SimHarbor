"""Entrypoint for the coordinator and non-executing Linux inspection replicas."""

import os
import sys
from pathlib import Path

from . import cloud_server, cloud_worker
from .cloud_client import Client, load_profile, write_profile
from .common import encode, parse_json
from .errors import Failure, require

PROFILE = Path("/profile/worker.json")


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["bootstrap"]:
        cloud_server.initialize(sys.stdin.buffer.read(128).decode("ascii"))
    elif sys.argv[1:] == ["backup"]:
        from .cloud_backup import backup

        backup(sys.stdout.buffer, sys.stdin.buffer.read(128).decode("ascii"))
    elif sys.argv[1:] == ["restore"]:
        from .cloud_backup import restore

        print(encode(restore(sys.stdin.buffer)))
    elif sys.argv[1:] == ["serve"]:
        with cloud_server.Server(("0.0.0.0", 8080)) as server:
            server.serve_forever()
    elif sys.argv[1:] == ["seed"]:
        profile = parse_json(sys.stdin.buffer.read(256 << 10))
        require(profile["role"] == "worker" and profile["kinds"] == ["inspect"], "inspection worker")
        write_profile(PROFILE, profile, exclusive=False)
    elif sys.argv[1:] == ["worker"]:
        client = Client(load_profile(PROFILE))
        cloud_worker.run_cli(client, interval=0.5)
    else:
        raise Failure("INVALID_ARGUMENT", "Unknown container role.")


if __name__ == "__main__":
    try:
        main()
    except Failure as exc:
        print(exc.code, file=sys.stderr)
        sys.exit(exc.exit_code)
