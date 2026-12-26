"""Run the bundled StoreKit 2 XCTest suite on a fresh Simulator and keep only scoped evidence."""

import argparse
import os
import re
import shutil
import signal
import sys
import tempfile
import time
import uuid
from pathlib import Path

from . import devices
from .common import encode, parse_json, run, write_json
from .errors import Failure, require
from .session import manage, provision
from .workspace import configure

SAMPLE = Path(__file__).resolve().parents[1] / "examples/Storefront"
DEFAULT = SAMPLE / "Products.storekit"
NAME = "storefront"
CASES = {
    "testCatalog": None,
    "testPurchaseAndRestore": "purchase",
    "testRefundRevokesAccess": "refund",
    "testPurchaseFailure": "failure",
    "testAskToBuyApproval": "pending",
    "testAskToBuyDeclined": None,
}


def catalog(path=DEFAULT, product_id=None):
    """Project one supported local product onto a known, offline Xcode configuration."""
    path = Path(path).expanduser()
    require(path.suffix == ".storekit" and path.is_file(), "local .storekit file")
    with path.open("rb") as file:
        raw = file.read(2**20 + 1)
    require(len(raw) <= 2**20, "StoreKit configuration up to 1 MiB")
    data = parse_json(raw)
    require(type(data) is dict and type(data.get("products")) is list, "StoreKit products array")
    offers = data["products"]
    require(all(type(item) is dict for item in offers), "StoreKit product")
    if product_id is None:
        matches = [item for item in offers if item.get("type") == "NonConsumable"]
        require(len(matches) == 1, "exactly one NonConsumable, or specify --product")
        product_id = matches[0].get("productID")
    require(
        type(product_id) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", product_id), "product ID"
    )
    matches = [item for item in offers if item.get("productID") == product_id]
    require(len(matches) == 1 and matches[0].get("type") == "NonConsumable", "unique NonConsumable product")
    item = matches[0]
    price = item.get("displayPrice")
    require(
        type(price) is str
        and re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,2})?", price)
        and float(price) > 0,
        "positive USD displayPrice string",
    )
    locales = item.get("localizations")
    require(type(locales) is list and all(type(row) is dict for row in locales), "localizations")
    english = [row for row in locales if row.get("locale") == "en_US"]
    require(len(english) == 1, "one en_US localization")
    title = english[0].get("displayName")
    description = english[0].get("description")
    for label, value, limit in (("displayName", title, 64), ("description", description, 256)):
        require(type(value) is str and value.strip() and value.isprintable() and len(value) <= limit, label)
    # Never inherit team, account, sync settings or executable code from a caller.
    fixture = parse_json(DEFAULT.read_bytes())
    fixture["products"][0].update(
        productID=product_id,
        displayPrice=price,
        referenceName=title,
        localizations=[{"locale": "en_US", "displayName": title, "description": description}],
    )
    return fixture


def verify_tests(counts, tree, udid):
    expected = len(CASES)
    if counts != {"passedTests": expected, "failedTests": 0, "skippedTests": 0, "totalTestCount": expected}:
        raise Failure("TESTS_INCOMPLETE", "Expected all Storefront cases to pass without skips.", 1)
    targets = tree.get("devices", [])
    if len(targets) != 1 or targets[0].get("deviceId") != udid or targets[0].get("platform") != "iOS Simulator":
        raise Failure("TARGET_MISMATCH", "StoreKit evidence must be from the new simulator.", 1)
    pending, passed = list(tree.get("testNodes", [])), []
    while pending:
        node = pending.pop()
        if node.get("nodeType") == "Test Case":
            if node.get("result") != "Passed":
                raise Failure("TESTS_INCOMPLETE", "A StoreKit test did not pass.", 1)
            passed.append(node.get("nodeIdentifier"))
        pending.extend(node.get("children", []))
    if len(passed) != expected or set(passed) != {f"StorefrontTests/{name}()" for name in CASES}:
        raise Failure("TESTS_INCOMPLETE", "Storefront XCTest case identities did not match.", 1)
    return sorted(CASES)


def screenshots(bundle, folder, udid):
    results = {}
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        exports = Path(temporary) / "attachments"
        run(
            ["xcrun", "xcresulttool", "export", "attachments", "--path", bundle, "--output-path", exports],
            timeout=90,
        )
        for test in parse_json((exports / "manifest.json").read_bytes()):
            identifier = test["testIdentifier"]
            for name, image in CASES.items():
                if not image or identifier != f"StorefrontTests/{name}()":
                    continue
                for item in test["attachments"]:
                    if item.get("deviceId") != udid or not item["suggestedHumanReadableName"].startswith(
                        image + "_"
                    ):
                        continue
                    filename = item["exportedFileName"]
                    require(
                        re.fullmatch(r"[A-Za-z0-9_-]+\.png", filename) and image not in results,
                        "unique screenshot",
                    )
                    source = exports / filename
                    require(not source.is_symlink() and source.is_file(), "regular XCTest screenshot")
                    with source.open("rb") as f:
                        require(f.read(8) == b"\x89PNG\r\n\x1a\n", "XCTest screenshot PNG")
                    results[image] = image + ".png"
                    shutil.copyfile(source, folder / results[image])
    if set(results) != {image for image in CASES.values() if image}:
        raise Failure("EVIDENCE_MISSING", "Missing StoreKit screen evidence.", 1)
    return results


def verify(fixture, device=None, runtime=None):
    folder = Path(tempfile.mkdtemp(prefix="simharbor-storekit-")).resolve()
    previous = os.environ.get("SIMHARBOR_HOME")
    os.environ["SIMHARBOR_HOME"] = str(folder / "home")
    product = fixture["products"][0]
    identity = uuid.uuid4().hex
    report = {
        "passed": False,
        "removed": False,
        "folder": str(folder),
        "productID": product["productID"],
        "displayPrice": product["displayPrice"],
    }
    print(f"StoreKit evidence: {folder}", file=sys.stderr, flush=True)
    started = time.monotonic()
    complete = False
    try:
        project = folder / "Storefront"
        shutil.copytree(SAMPLE, project, ignore=shutil.ignore_patterns("xcuserdata", "DerivedData", ".build"))
        write_json(project / "Products.storekit", fixture)
        box = provision(NAME, configure(project), device, runtime, identity=identity)
        state = box.state()
        report.update(device=state["device"], ios=state["runtime"])
        receipt = box.call("test")
        bundle = receipt["resultBundle"]
        tree = parse_json(run(["xcrun", "xcresulttool", "get", "test-results", "tests", "--path", bundle]))
        report["cases"] = verify_tests(receipt["tests"], tree, state["udid"])
        report["screenshots"] = screenshots(bundle, folder, state["udid"])
        complete = True
    except (Failure, OSError, KeyboardInterrupt) as exc:
        report["error"] = (
            {"code": exc.code, "message": str(exc)}
            if isinstance(exc, Failure)
            else {"message": str(exc) or "Interrupted"}
        )
    finally:
        try:
            if (devices.path_for(NAME) / "state.json").is_file():
                manage(NAME, "rm", identity=identity)
            report["removed"] = True
        except (Failure, OSError) as exc:
            report["cleanupError"] = str(exc)
        finally:
            if previous is None:
                os.environ.pop("SIMHARBOR_HOME", None)
            else:
                os.environ["SIMHARBOR_HOME"] = previous
            report["passed"] = complete and report["removed"] and "error" not in report
            report["durationMs"] = round((time.monotonic() - started) * 1000)
            write_json(folder / "report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device")
    parser.add_argument("--runtime")
    parser.add_argument(
        "--config", type=Path, default=DEFAULT, help="local .storekit catalog with a US non-consumable"
    )
    parser.add_argument("--product", help="select one non-consumable by product ID")
    parser.add_argument(
        "--validate-only", action="store_true", help="check fixture compatibility without a simulator"
    )
    args = parser.parse_args()
    try:
        fixture = catalog(args.config, args.product)
    except (Failure, OSError) as exc:
        parser.error(str(exc))
    if args.validate_only:
        item = fixture["products"][0]
        print(encode({"valid": True, "productID": item["productID"], "displayPrice": item["displayPrice"]}))
        return 0
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    report = verify(fixture, args.device, args.runtime)
    print(encode(report))
    return 0 if report["passed"] else 1
