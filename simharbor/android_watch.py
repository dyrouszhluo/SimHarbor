"""Android Watch uses a private run-as directory and an authenticated RuntimeKit action."""

import contextlib
import re

from . import android_files, animation, watch_session
from .errors import Failure

ACTION = "animationWatch"


class AndroidProbe:
    def __init__(self, device, status, trigger):
        self.device = device
        self.status = status
        self.trigger = trigger

    def command(self, *args):
        return self.device.command("shell", "run-as", self.device.state["package"], *args, timeout=5, check=False)

    def exists(self, name, limit):
        stat = self.command("stat", "-c", "%F:%s", "files/" + name)
        if stat is None:
            return False
        match = re.fullmatch(r"regular file:(\d{1,10})", stat)
        if not match or not 0 < int(match[1]) <= limit:
            raise Failure("WATCH_FILE_INVALID", "Expected a bounded regular watch file.", 3)
        return True

    def remove(self, *names):
        with contextlib.suppress(Failure):
            self.command("rm", "-f", *("files/" + name for name in names))

    def send(self, name, path):
        android_files.transfer(self.device, name, source=path)
        self.trigger()

    def receive(self, name, path):
        android_files.transfer(self.device, name, out=path)


def execute(device, op, params, status, trigger):
    store = animation.Recordings(device.base / "animation-watch", "android")
    return watch_session.execute(AndroidProbe(device, status, trigger), store, op, params)
