#!/usr/bin/env bash
# Run motion specs against one live session and write JSON plus JUnit evidence.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 - "$root" "$@" <<'PY'
import argparse
import json
import os
import re
import subprocess
import sys
import time
from xml.etree import ElementTree as ET

root = sys.argv[1]
parser = argparse.ArgumentParser(prog="check-motion.sh", allow_abbrev=False)
parser.add_argument("--project", required=True)
parser.add_argument("--session", required=True)
parser.add_argument("--output-dir", required=True)
parser.add_argument("--bundled", action="store_true")
parser.add_argument("names", nargs="+", metavar="NAME")
args = parser.parse_args(sys.argv[2:])
if len(set(args.names)) != len(args.names) or not all(
        re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name) for name in args.names):
    parser.error("NAME must be unique spec names")
try:
    os.mkdir(args.output_dir)
except OSError as exc:
    parser.error("--output-dir must be a new directory: %s" % exc.strerror)

def clean(value):
    return re.sub(r"[^\x20-\x7e\u00a0-\ud7ff\ue000-\ufffd]", " ", str(value))

suites, status = ET.Element("testsuites"), 0
for index, name in enumerate(args.names):
    if index:  # Let the previous scene's views go away.
        time.sleep(1)
    command = [os.path.join(root, "bin", "apploop"), "--project", args.project, "--json", "motion", "run",
               "--name", name, "--session-id", args.session] + (["--bundled"] if args.bundled else [])
    done = subprocess.run(command, stdout=subprocess.PIPE, universal_newlines=True)
    try:
        result = json.loads(done.stdout)
        if type(result) is not dict:
            raise ValueError
    except ValueError:
        result = {"error": {"code": "NO_RESULT", "message": "apploop printed no result."}}
    code = done.returncode if done.returncode > 0 else (4 if done.returncode < 0 or "error" in result else 0)
    with open(os.path.join(args.output_dir, name + ".json"), "w") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    suite = ET.SubElement(suites, "testsuite", name="motion." + name)
    runs = result.get("runs") or []
    if not runs:
        error = result.get("error") or {}
        case = ET.SubElement(suite, "testcase", classname="motion." + name, name="run")
        ET.SubElement(case, "error", type=clean(error.get("code", "NO_RESULT")),
                      message=clean(error.get("message", "No checks ran.")))
        code = code or 4
    for number, run in enumerate(runs, 1):
        for check in run["checks"]:
            label = check["id"] if len(runs) == 1 else "%s#%d" % (check["id"], number)
            case = ET.SubElement(suite, "testcase", classname="motion." + name, name=clean(label))
            if check["outcome"] != "passed":
                detail = {key: check.get(key) for key in ("reason", "measured", "limit", "atMs")}
                ET.SubElement(case, "failure" if check["outcome"] == "failed" else "error",
                              type=check["outcome"], message=clean(json.dumps(detail)))
    for attribute, tag in (("tests", "testcase"), ("failures", "testcase/failure"), ("errors", "testcase/error")):
        suite.set(attribute, str(len(suite.findall(tag))))
    print("%s: %s" % (name, result.get("outcome", "error")))
    status = status or code

ET.ElementTree(suites).write(os.path.join(args.output_dir, "motion.junit.xml"), encoding="utf-8",
                             xml_declaration=True)
sys.exit(status)
PY
