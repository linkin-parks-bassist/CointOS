# Android Hub chat typography

| Chat element | Previous size / line height (sp) | New size / line height (sp) |
| --- | ---: | ---: |
| Incoming and outgoing message text | 16 / 24 | 14 / 20 |
| Message time | 13 / 19 | 12 / 17 |
| Composer draft and “Message” placeholder | 16 / 24 | 14 / 20 |

The body and composer use Hub’s `bodyMedium`. The time keeps the normal weight of `bodySmall`. Both bubble colours use the same metrics. The shared type scale, section headers and buttons are unchanged.

`BubbleTimestampTest` reads Compose text layouts for both message directions, the draft and the empty field. It checks the clock’s position and contrast on both backgrounds. Native API 35 captures at 360 × 740 dp (xhdpi): [single line](frames/timestamps-single.png) and [wrapped](frames/timestamps-multi.png).

## Reproduce from android/

The clean offline JDK 21 run with `--max-workers=2` assembled the debug APK and passed 170 tests across 40 suites (zero failures, errors or skips). The archive includes both timestamp frames and all 40 JUnit XML files.

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$(mktemp -d)
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest
```

## Verify the archived run from the repository root

Run before rebuilding because JUnit records elapsed time and timestamps.

```sh
python3 - <<'PY'
from pathlib import Path
import subprocess, xml.etree.ElementTree as ET
d = Path('.local/reports/chat-font-size')
out = Path('android/app/build/test-results/testDebugUnitTest')
def committed(path):
    return subprocess.check_output(['git', 'show', f'HEAD:{path}'])
assert committed(d/'gate.exit').strip() == b'0'
assert b'BUILD SUCCESSFUL' in committed(d/'gate.log')
files = subprocess.check_output(['git','ls-tree','-r','--name-only','HEAD',str(d)], text=True).splitlines()
xml = {Path(f) for f in files if f.endswith('.xml')}
assert xml and xml == {d/f.name for f in out.glob('*.xml')}
total = 0
for f in sorted(xml):
    raw = committed(f)
    assert raw == (out/f.name).read_bytes(), f
    suite = ET.fromstring(raw)
    assert all(int(suite.attrib[k]) == 0 for k in ('failures','errors','skipped')), f
    assert len(suite.findall('testcase')) == int(suite.attrib['tests']), f
    total += int(suite.attrib['tests'])
print(len(xml), 'suites;', total, 'passed')
PY
```
