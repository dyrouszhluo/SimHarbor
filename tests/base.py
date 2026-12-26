import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from simharbor import devices
from simharbor.common import mkdir
from simharbor.errors import Failure
from simharbor.workspace import workspace


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="harbor-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, SIMHARBOR_HOME=str(self.root / "local"))
        env.start()
        self.addCleanup(env.stop)
        self.state = self.sandbox("alpha")
        self.work = workspace(self.state)

    def sandbox(self, name):
        source = mkdir(self.root / "original")
        identity = uuid.uuid4().hex
        state = {
            "id": identity,
            "name": name,
            "version": 1,
            "udid": str(uuid.uuid4()).upper(),
            "label": f"SimHarbor-{name}-{identity[:12]}",
            "runtime": "19.0",
            "device": "iPhone Test",
            "config": {
                "kind": "xcode",
                "mode": "copy",
                "source": str(source),
                "path": "App.xcodeproj",
                "scheme": "App",
            },
        }
        mkdir(devices.path_for(name))
        mkdir(workspace(state) / "Sources")
        (workspace(state) / "Sources/App.swift").write_bytes(b"var saved = false\r\n")
        (workspace(state) / "Sources/Model.swift").write_text("let status = 0\n")
        (workspace(state) / "Settings.json").write_text("{}")
        devices.save(state)
        return state

    def raises(self, code, func, *args, **kwargs):
        with self.assertRaises(Failure) as exc:
            func(*args, **kwargs)
        self.assertEqual(exc.exception.code, code, str(exc.exception))
        return exc.exception


def task(**overrides):
    return {
        "version": 1,
        "name": "save",
        "goal": "Remember this",
        "maxAttempts": 3,
        "editable": ["Sources/App.swift"],
        "readOnly": ["Sources/Model.swift"],
        "creatable": ["Sources/New.swift"],
        "scenarios": [{"name": "launch", "steps": [{"op": "ui.wait", "args": {"target": "saved"}}]}],
        **overrides,
    }
