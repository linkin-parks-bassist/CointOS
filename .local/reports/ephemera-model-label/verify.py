"""Compare this commit's entire model label report XML set to the clean Gradle output."""
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

report = Path(__file__).resolve().parent
repo = report.parents[2]
output = repo / 'android/app/build/test-results/testDebugUnitTest'

def git(*args):
    return subprocess.check_output(['git', *args], cwd=repo)

prefix = str((report / 'xml').relative_to(repo)) + '/'
archived = git('ls-tree', '-r', '--name-only', 'HEAD', '--', prefix).decode().splitlines()
expected = {prefix + f.name for f in output.glob('*.xml')}
assert expected and set(archived) == expected, set(archived) ^ expected
totals = dict.fromkeys(('tests', 'failures', 'errors', 'skipped'), 0)
for path in archived:
    data = git('show', 'HEAD:' + path)
    assert data == (output / Path(path).name).read_bytes(), path
    root = ET.fromstring(data)
    assert len(root.findall('testcase')) == int(root.attrib['tests']), path
    for key in totals:
        totals[key] += int(root.attrib[key])
assert totals['tests'] > 0 and not any(totals[key] for key in ('failures', 'errors', 'skipped'))
assert (report / 'gate.exit').read_text().strip() == '0'
print(len(archived), 'byte-identical suites:', totals)
