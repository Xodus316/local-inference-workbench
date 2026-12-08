"""Run unittest discovery and write JUnit XML. Standard library only.

Copied into each run's workspace at .agentic/tools/ so gate commands can use it
inside any sandbox image that has Python:

    python .agentic/tools/junit_unittest.py tests/acceptance .agentic/junit.xml
"""
import json
from pathlib import Path
import sys
import time
import traceback
import unittest
import xml.etree.ElementTree as ET


class Recorder(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records, self._started = [], {}

    def startTest(self, test):
        self._started[test.id()] = time.monotonic()
        super().startTest(test)

    def _record(self, test, status, err=None, reason=""):
        identity = test.id()
        owner, _, name = identity.rpartition(".")
        message = reason
        if err is not None:
            message = "".join(traceback.format_exception(*err))[-4000:]
        self.records.append((owner or identity, name or identity, status, message,
                             time.monotonic() - self._started.get(identity, time.monotonic())))

    def addSuccess(self, test):
        super().addSuccess(test)
        self._record(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._record(test, "failure", err)

    def addError(self, test, err):
        super().addError(test, err)
        self._record(test, "error", err)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._record(test, "skipped", reason=reason)

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._record(test, "failure", reason="expectedFailure is not allowed in acceptance tests")

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._record(test, "failure", reason="unexpected success")


def main(argv):
    start, output = argv[1], argv[2]
    args = argv[3:]
    selection = None
    if "--selected" in args:
        index = args.index("--selected")
        selection = set(json.loads(Path(args[index + 1]).read_text(encoding="utf-8")))
        args = args[:index] + args[index + 2:]
    top = args[0] if args else start
    loader = unittest.TestLoader()
    suite = loader.discover(start, top_level_dir=top)
    if selection is not None:
        def leaves(group):
            for test in group:
                if isinstance(test, unittest.TestSuite):
                    yield from leaves(test)
                elif test.id() in selection:
                    yield test
        suite = unittest.TestSuite(leaves(suite))
    runner = unittest.TextTestRunner(resultclass=Recorder, verbosity=2)
    result = runner.run(suite)
    root = ET.Element("testsuite", name="acceptance", tests=str(len(result.records)))
    for owner, name, status, message, seconds in result.records:
        case = ET.SubElement(root, "testcase", classname=owner, name=name, time=f"{seconds:.3f}")
        if status in {"failure", "error"}:
            node = ET.SubElement(case, status, message=message.strip().splitlines()[-1][:300] if message.strip() else status)
            node.text = message
        elif status == "skipped":
            ET.SubElement(case, "skipped", message=message)
    ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)
    return 0 if result.wasSuccessful() and not result.skipped else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
