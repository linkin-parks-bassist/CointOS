set -euo pipefail
cd "$(dirname "$0")"
export ADB_LIBUSB=1 ANDROID_HOME=$HOME/Android/Sdk
adb=$ANDROID_HOME/platform-tools/adb
name=$1
port=5586; tcp=31783
if [[ $name == before ]]; then port=5584; tcp=31784; fi
: >"$name.queue"
python3 inbox.py "$name" "$tcp" >"$name.network" & server=$!
$ANDROID_HOME/emulator/emulator @HubOTA34 -read-only -no-window -no-audio -no-snapshot -gpu swiftshader_indirect -port "$port" >"$name.emu" 2>&1 & emu=$!
a() { "$adb" -s "emulator-$port" "$@"; }
s() { a shell "$@"; }
cleanup(){ a emu kill || kill "$emu"; kill "$server"; }
trap cleanup EXIT
for i in {1..60}; do if [[ $(s getprop sys.boot_completed || :) == 1 ]]; then break; fi; sleep 1; done
s input keyevent 82
s settings put system screen_off_timeout 1800000
a install -r -d "$TMPDIR/opencode/$name.apk"
p=org.cointos.hub
s pm clear $p
s pm grant $p android.permission.POST_NOTIFICATIONS
s dumpsys battery unplug
s logcat -c
a logcat -b events -v epoch -s notification_enqueue am_proc_start device_idle | grep --line-buffered -E "org.cointos.hub|device_idle:" > "$name.events" &
s am broadcast --include-stopped-packages -n $p/.Seed
s am set-standby-bucket $p active
s am get-standby-bucket $p
stamp(){ date +%s.%3N; s date +%s.%3N; }
send(){ stamp; python3 -c 'import time,json,sys; n=int(sys.argv[1]); print(json.dumps(dict(seq=n,agent="probe"+str(n),name="Probe",text="Synthetic "+str(n),at=time.time())))' "$1" | tee -a "$name.queue"; }
state(){ stamp; s dumpsys deviceidle get deep; s dumpsys alarm | grep -E -A4 'ELAPSED_WAKEUP.*org.cointos.hub' | head -15 || :; s dumpsys jobscheduler $p | grep -E 'JOB #|Satisfied constraints|Unsatisfied constraints|Run time:|Ready:|STOP-P|START:' || :; s dumpsys notification --noredact | grep -E 'NotificationRecord.*org.cointos.hub|inbox.seq=|android.text=.*Synthetic' | head -20 || :; }
waitfor(){ for ((i=0;i<$2;i++)); do if s logcat -b events -d -s notification_enqueue | grep -q "org.cointos.hub,31,probe$1"; then return; fi; sleep 1; done; echo timeout; }
# Same offsets after each prior delivery, without forcing any jobs.
sleep 8
for i in 1 2; do
    sleep 4; send $i; waitfor $i 145; state
done
s input keyevent 223; s dumpsys deviceidle force-idle
s am kill $p; s pidof $p || echo cold
send 3; state
sleep 135; state
if [[ $name == after ]]; then
    send 4
fi
stamp; s dumpsys deviceidle unforce; s input keyevent 224; stamp
if [[ $name == after ]]; then waitfor 4 60; else waitfor 3 60; fi
state
s logcat -b events -d -v epoch | grep -E '(notification_enqueue|job_|device_idle|am_proc_start).*org.cointos.hub|device_idle:' | cut -c1-220
s logcat -d -v epoch -s HubInbox
