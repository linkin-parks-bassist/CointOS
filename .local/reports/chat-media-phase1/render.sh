#!/bin/bash
# Run only once Gradle and the HTTP proof have succeeded. This uses a read-only AVD.
set -euo pipefail
out=$(cd "$(dirname "$0")" && pwd)
cd "$out/../../../android"
export ANDROID_HOME=${ANDROID_HOME:-$HOME/Android/Sdk} ADB_LIBUSB=1
adb=$ANDROID_HOME/platform-tools/adb
avd=$ANDROID_HOME/emulator/emulator
serial=emulator-5584
hostpgrep() { systemd-run --user --wait --pipe --quiet /usr/bin/pgrep "$@"; }
# The station has a private PID namespace. Check both views and the shared ports.
if pgrep -f emulator || hostpgrep -f '[e]mulator' || hostpgrep -f '[q]emu-system' || hostpgrep -ax adb ||
    ss -Hltn | grep -Eq ':(5037|558[0-5]) '; then echo 'Emulator or adb busy'; exit 3; fi
[[ -f app/build/media-fixture.apk ]]
log=$(mktemp)
"$avd" @HubOTA34 -read-only -no-window -no-audio -no-snapshot -gpu swiftshader_indirect -port 5584 >"$log" 2>&1 &
pid=$!
cleanup() {
    rc=$?
    set +e
    if kill -0 "$pid" 2>/dev/null; then
        timeout 4 "$adb" -s "$serial" emu kill >/dev/null 2>&1 || kill "$pid" 2>/dev/null
    fi
    "$adb" kill-server
    if pgrep -ax adb || hostpgrep -ax adb; then echo 'adb still running'; rc=1; else echo 'adb kill-server: verified empty'; fi
    if [[ $rc != 0 ]]; then tail -15 "$log"; fi
    rm -f "$log"
    wait "$pid" 2>/dev/null
    exit "$rc"
}
trap cleanup EXIT
a() { timeout 20 "$adb" -s "$serial" "$@"; }
for i in $(seq 1 70); do
    kill -0 "$pid" || exit 1
    if [[ $(a shell getprop sys.boot_completed 2>/dev/null | tr -d '\r') == 1 ]]; then break; fi
    sleep 1
done
[[ $(a shell getprop sys.boot_completed | tr -d '\r') == 1 ]]
[[ $(a shell getprop ro.kernel.qemu | tr -d '\r') == 1 ]]
a shell input keyevent 82
a install -r app/build/media-fixture.apk
a shell am start -W -S -n org.cointos.hub.mediatest/org.cointos.hub.MediaActivity
sleep 3
a exec-out screencap -p > "$out/inline.png"
a shell 'uiautomator dump /sdcard/media.xml >/dev/null && cat /sdcard/media.xml' > "$out/inline.xml"
read -r x y < <(python3 - "$out/inline.xml" <<'PY'
from xml.etree import ElementTree as ET
import re,sys
nodes=list(ET.parse(sys.argv[1]).iter('node'))
assert any('Hub artwork' in n.get('text','') for n in nodes)
node=next(n for n in nodes if 'Image hub.png' in n.get('content-desc',''))
x,y,r,b=map(int,re.findall(r'\d+',node.get('bounds')))
assert r-x>200 and b-y>200
print((x+r)//2,(y+b)//2)
PY
)
a shell input tap "$x" "$y"
sleep 1
a exec-out screencap -p > "$out/fullscreen.png"
a shell 'uiautomator dump /sdcard/media.xml >/dev/null && cat /sdcard/media.xml' > "$out/fullscreen.xml"
grep -q 'Save' "$out/fullscreen.xml"
echo 'Inline image, caption and tap-to-enlarge verified on HubOTA34.'
