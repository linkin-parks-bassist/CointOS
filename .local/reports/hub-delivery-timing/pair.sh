set -eu
cd "$(dirname "$0")"
export ADB_LIBUSB=1 ANDROID_ADB_SERVER_PORT=5041
cleanup(){ ~/Android/Sdk/platform-tools/adb kill-server; if pgrep -ax adb; then exit 1; fi; echo 'No adb process.'; }
trap cleanup EXIT
~/Android/Sdk/platform-tools/adb start-server
bash run.sh before > before.log 2>&1 & first=$!
bash run.sh after > after.log 2>&1 & second=$!
rc=0
wait "$first" || rc=1
wait "$second" || rc=1
exit "$rc"
