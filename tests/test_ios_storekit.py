"""The StoreKit verifier only accepts evidence from the expected hosted tests."""

import copy
import io
import os
import plistlib
from unittest.mock import patch

from simharbor import cli, contract, devices, ios_device, ios_storekit
from simharbor.common import encode, parse_json, write_json
from simharbor.errors import Failure
from simharbor.session import Session
from tests.base import Case


class StoreKitTests(Case):
    def setUp(self):
        super().setUp()
        self.catalog = ios_storekit.catalog()
        self.offer = self.catalog["products"][0]
        self.file = self.root / "Example.storekit"
        self.udid = self.state["udid"]
        self.nodes = [
            {"nodeType": "Test Case", "nodeIdentifier": f"StorefrontTests/{name}()", "result": "Passed"}
            for name in ios_storekit.CASES
        ]
        self.tree = {
            "devices": [{"deviceId": self.udid, "platform": "iOS Simulator"}],
            "testNodes": [{"children": self.nodes}],
        }
        self.counts = {"passedTests": 6, "totalTestCount": 6, "failedTests": 0, "skippedTests": 0}

    def test_read_only_product_selection_does_not_import_team_or_sync_settings(self):
        data = copy.deepcopy(self.catalog)
        data["settings"].update(_developerTeamID="unrelated", _syncAllProducts=True)
        data["products"].append({**self.offer, "productID": "test.choice", "displayPrice": "9.99"})
        write_json(self.file, data)
        self.raises("INVALID_ARGUMENT", ios_storekit.catalog, self.file)
        selected = ios_storekit.catalog(self.file, "test.choice")
        self.assertEqual(selected["settings"], self.catalog["settings"])
        self.assertEqual(len(selected["products"]), 1)
        self.assertEqual(selected["products"][0]["displayPrice"], "9.99")
        self.assertEqual(parse_json(self.file.read_bytes()), data)

    def test_invalid_local_fixture_cannot_boot_a_device(self):
        for changes in (
            {"type": "Consumable"},
            {"displayPrice": 2},
            {"displayPrice": "0.00"},
            {"displayPrice": "1e9"},
            {"productID": "not/a/product"},
            {"localizations": []},
            {"localizations": [{"locale": "en_US", "displayName": "test"}]},
        ):
            write_json(self.file, {"products": [{**self.offer, **changes}]})
            self.raises("INVALID_ARGUMENT", ios_storekit.catalog, self.file)
        write_json(self.file, {"products": [self.offer, self.offer]})
        self.raises("INVALID_ARGUMENT", ios_storekit.catalog, self.file, self.offer["productID"])
        self.file.write_bytes(b" " * (2**20 + 1))
        self.raises("INVALID_ARGUMENT", ios_storekit.catalog, self.file)
        with (
            patch("sys.argv", ["storekit-test", "--config", str(self.file)]),
            patch("sys.stderr", io.StringIO()),
            patch.object(ios_storekit, "provision") as create,
            self.assertRaises(SystemExit),
        ):
            ios_storekit.main()
        create.assert_not_called()

    def test_exact_case_identity_device_and_no_skips_are_mandatory(self):
        verify = ios_storekit.verify_tests
        self.assertEqual(len(verify(self.counts, self.tree, self.udid)), 6)
        self.raises("TARGET_MISMATCH", verify, self.counts, self.tree, "other")
        self.raises("TESTS_INCOMPLETE", verify, {**self.counts, "skippedTests": 1}, self.tree, self.udid)
        self.nodes[0]["result"] = "Failed"
        self.raises("TESTS_INCOMPLETE", verify, self.counts, self.tree, self.udid)
        self.nodes[0] = self.nodes[1]
        self.raises("TESTS_INCOMPLETE", verify, self.counts, self.tree, self.udid)

    def test_missing_or_untrusted_screenshot_cannot_pass(self):
        def export(args, **kwargs):
            from pathlib import Path

            target = Path(args[-1])
            target.mkdir()
            write_json(target / "manifest.json", manifest)

        manifest = []
        with patch.object(ios_storekit, "run", side_effect=export):
            self.raises("EVIDENCE_MISSING", ios_storekit.screenshots, "results", self.root, self.udid)
            manifest.append(
                {
                    "testIdentifier": "StorefrontTests/testPurchaseAndRestore()",
                    "attachments": [
                        {
                            "deviceId": self.udid,
                            "suggestedHumanReadableName": "purchase_0.png",
                            "exportedFileName": "../other.png",
                        }
                    ],
                }
            )
            self.raises("INVALID_ARGUMENT", ios_storekit.screenshots, "results", self.root, self.udid)

    def test_interruption_restores_home_and_cleans_only_the_new_identity(self):
        before = os.environ["SIMHARBOR_HOME"]
        folder = self.root / "verify"
        folder.mkdir()

        def create(name, cfg, device, runtime, *, identity):
            self.assertNotEqual(os.environ["SIMHARBOR_HOME"], before)
            path = devices.path_for(name)
            path.mkdir(parents=True)
            write_json(path / "state.json", {"id": identity})
            raise KeyboardInterrupt

        with (
            patch.object(ios_storekit.tempfile, "mkdtemp", return_value=str(folder)),
            patch.object(ios_storekit, "provision", side_effect=create) as provision,
            patch.object(ios_storekit, "manage") as cleanup,
            patch("sys.stderr", io.StringIO()),
        ):
            report = ios_storekit.verify(self.catalog)
        self.assertFalse(report["passed"])
        self.assertTrue(report["removed"])
        self.assertEqual(os.environ["SIMHARBOR_HOME"], before)
        cleanup.assert_called_once_with("storefront", "rm", identity=provision.call_args.kwargs["identity"])


class RouteAndAppInfoTests(Case):
    def test_route_uses_stdin_with_no_coordinates_in_receipt_or_error(self):
        flags = cli.parser().parse_args(
            ["route", "alpha", "--point", "10", "-20", "--point", "11", "-21", "--speed", "4"]
        )
        op, params = ios_device.route_args(flags)
        contract.validate(params, contract.OPS[op].inputs)
        with patch.object(ios_device, "sim") as sim:
            result = ios_device.route(self.state["udid"], op, params)
            self.assertNotIn("-20", encode(result))
            self.assertEqual(result["points"], 2)
            sim.assert_called_once_with(
                "location",
                self.state["udid"],
                "start",
                "--speed=4.0",
                "--interval=1",
                "-",
                stdin=b"10.00000000,-20.00000000\n11.00000000,-21.00000000\n",
            )
            ios_device.route(self.state["udid"], "device.routeStop", {})
            sim.assert_called_with("location", self.state["udid"], "clear")
            sim.side_effect = Failure("COMMAND_FAILED", "Raw text", detail="10,-20")
            error = self.raises("ROUTE_UNCONFIRMED", ios_device.route, self.state["udid"], op, params)
            self.assertNotIn("-20", encode(error.public()))
            self.assertEqual(error.details["written"], "unknown")

    def test_route_bounds_reject_before_device_access(self):
        valid = {"latitude": 0, "longitude": 0}
        with patch.object(devices, "verify") as verify:
            for points in (
                [valid],
                [valid] * 101,
                [valid, {"latitude": 2}],
                [valid, {**valid, "longitude": 181}],
            ):
                self.raises("INVALID_ARGUMENT", Session("alpha").call, "device.route", {"waypoints": points})
            for bad in ({"speed": 0}, {"interval": float("nan")}, {"path": "/tmp/a.gpx"}):
                self.raises(
                    "INVALID_ARGUMENT",
                    Session("alpha").call,
                    "device.route",
                    {"waypoints": [valid, valid], **bad},
                )
            self.raises("INVALID_ARGUMENT", Session("alpha").call, "device.routeStop", {"device": "other"})
            verify.assert_not_called()
        args = cli.parser().parse_args(["route", "alpha", "--stop", "--speed", "2"])
        self.raises("INVALID_ARGUMENT", ios_device.route_args, args)

    def test_appinfo_drops_private_paths_and_rejects_mismatched_install(self):
        bundle = "dev.simharbor.Storefront"
        self.state["installed"] = {"bundleId": bundle}
        info = {
            "CFBundleIdentifier": bundle,
            "ApplicationType": "User",
            "Bundle": "/secret",
            "DataContainer": "/private",
        }
        (self.root / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": bundle, "CFBundleVersion": "5"})
        )
        with (
            patch.object(ios_device, "sim", return_value=b"plist") as sim,
            patch.object(ios_device, "run", return_value=encode(info)) as convert,
            patch.object(ios_device.runtime, "container", return_value=self.root),
        ):
            self.assertEqual(ios_device.app_info(self.state), {"type": "User", "bundleId": bundle, "build": "5"})
            sim.assert_called_once_with("appinfo", self.state["udid"], bundle, check=False, binary=True)
            convert.return_value = encode({"CFBundleIdentifier": "another"})
            self.raises("BUNDLE_MISMATCH", ios_device.app_info, self.state)
