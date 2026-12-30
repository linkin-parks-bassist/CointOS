#!/bin/bash
# HubOTA34: API 34, Pixel 2 1080x1920, English Gboard with default suggestions/autocorrect.
set -euo pipefail
cd "$(dirname "$0")/.."
export ANDROID_HOME=${ANDROID_HOME:-$HOME/Android/Sdk} ADB_LIBUSB=1
serial=${ANDROID_SERIAL:-emulator-5580}
[[ $serial =~ ^emulator-[0-9]+$ ]] || exit 2
out=${REPORT_DIR:-../.local/reports/hub-autocorrect}
mkdir -p "$out"
if [[ $# == 0 ]]; then bash ime-test/build.sh; fi
adb=$ANDROID_HOME/platform-tools/adb
a() { "$adb" -s "$serial" "$@"; }
s() { a shell "$@"; }
cleanup() {
    "$adb" kill-server
    if pgrep -ax adb; then echo 'adb still running' >&2; exit 1; fi
}
trap cleanup EXIT
[[ $(s getprop ro.kernel.qemu) == 1 ]]
[[ $(s settings get secure default_input_method) == com.google.android.inputmethod.latin/* ]]
s settings put secure show_ime_with_hard_keyboard 1
s input keyevent 82
a install -r "${1:-app/build/ime-test/fixture.apk}"
start() {
    s am start -W -S -n org.cointos.hub.imetest/org.cointos.hub.ImeActivity
    s 'sleep 0.7; input tap 400 1700; sleep 1'
}
typo() { s 'input tap 485 1250; input tap 270 1250; input tap 645 1400; sleep 0.5'; }
capture() {
    a exec-out screencap -p > "$out/$1.png"
    s dumpsys input_method | grep -E 'mInputShown=|mCursorCandStart=|inputType=.*privateImeOptions=' > "$out/$1.txt"
    s 'uiautomator dump /sdcard/ime.xml >/dev/null && cat /sdcard/ime.xml' > "$out/$1.xml"
    grep -oE 'text="[^"]+"' "$out/$1.xml"
    grep -Fq 'mInputShown=true' "$out/$1.txt"
}
candidate() {
    capture "$1"
    grep -F "mCursorCandStart=0 mCursorCandEnd=${#2}" "$out/$1.txt"
    grep -Fq "text=\"$2\"" "$out/$1.xml"
}
# Real soft-key taps, not adb input text (which bypasses keyboard composition).
start
# Send Hi, then compose Wrold before letting the local publish return.
s 'input tap 645 1400; input tap 805 1250; sleep 0.5; input tap 980 950; sleep 0.6'
s 'input tap 165 1250; input tap 380 1250; input tap 915 1250; input tap 970 1400; input tap 325 1400; sleep 0.5'
candidate pending Wrold
grep -Fq 'text="Receipt: pending"' "$out/pending.xml"
s 'input tap 125 125; sleep 0.5'
candidate echo Wrold
grep -Fq 'text="Receipt: Hi"' "$out/echo.xml"
s 'input tap 540 1710; sleep 0.5'
capture corrected
grep -Fq 'text="World "' "$out/corrected.xml"
# Deterministic InputConnection batch using the same composer on the emulator.
start
typo
candidate composing Teh
s 'input tap 410 125; sleep 0.5; input tap 125 125; sleep 0.5'
capture batch
grep -Fq 'text="Receipt: The"' "$out/batch.xml"
if grep -Fq 'text="The"' "$out/batch.xml"; then exit 1; fi
# Gboard Return, followed by a hardware Enter, must not publish.
start
s 'input tap 645 1400; input tap 805 1250; sleep 0.5; input tap 990 1710; sleep 0.5; input keyevent ENTER; sleep 0.5'
capture newline
python3 - "$out/newline.xml" <<'PY'
import sys
from xml.etree import ElementTree
nodes = ElementTree.parse(sys.argv[1]).iter('node')
texts = [node.get('text') for node in nodes]
assert 'Hi\n\n' in texts and 'Receipt: pending' in texts, texts
PY
echo "PASS: Gboard correction across delayed receipt, batched IME Send and multiline Enter ($out)"
