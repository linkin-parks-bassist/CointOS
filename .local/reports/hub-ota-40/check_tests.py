"""Check the archived suite XMLs, optionally comparing them with Gradle's originals."""
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


def files(directory):
    return {f.name: f.read_bytes() for f in directory.glob("*.xml")}


archive = files(Path(__file__).parent / "xml")
assert archive
if len(sys.argv) == 2:
    assert archive == files(Path(sys.argv[1]))
    print("Archive matches every original XML by name and bytes.")
count = 0
for name, data in sorted(archive.items()):
    suite = ET.fromstring(data)
    cases = suite.findall("testcase")
    assert suite.tag == "testsuite" and len(cases) == int(suite.attrib["tests"]), name
    for key in ("failures", "errors", "skipped"):
        assert int(suite.attrib[key]) == 0, name
    for tag in ("failure", "error", "skipped"):
        assert suite.find(".//" + tag) is None, name
    count += len(cases)
    print(name, len(cases))
print(f"{len(archive)} XML suites: {count} passed, 0 failed, 0 errors, 0 skipped.")
