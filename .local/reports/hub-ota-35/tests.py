"""Summarize the pinned clean build from its checkout root."""
from pathlib import Path
import xml.etree.ElementTree as ET

totals = dict(tests=0, failures=0, errors=0, skipped=0)
for path in sorted(Path("android/app/build/test-results/testDebugUnitTest").glob("TEST-*.xml")):
    suite = ET.parse(path).getroot()
    counts = {key: int(suite.attrib[key]) for key in totals}
    assert len(suite.findall("testcase")) == counts["tests"]
    print(suite.attrib["name"], counts)
    for key, value in counts.items():
        totals[key] += value
print("TOTAL", totals)
assert totals == dict(tests=147, failures=0, errors=0, skipped=0)
