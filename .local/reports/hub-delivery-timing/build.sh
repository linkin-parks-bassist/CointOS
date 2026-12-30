set -eu
cd "$(dirname "$0")"
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
work=$TMPDIR/opencode/timing-$1
mkdir -p "$work"
if [[ $1 == before ]]; then
    git -C ../../.. archive 72c4bfdf android | tar x -C "$work" --strip-components=1
else
    rsync -a --exclude build --exclude .gradle --exclude .kotlin ../../../android/ "$work/"
fi
cd "$work"
python3 - <<'PY'
from pathlib import Path
p=Path('app/src/main/AndroidManifest.xml'); p.write_text(p.read_text().replace('<provider ', '<receiver android:name=".Seed" android:exported="true" /><provider '))
p=Path('app/src/main/java/org/cointos/hub/Mailbox.kt'); s=p.read_text(); a=s.index('pairedExchange(http, route, null, started'); b=s.index('it.string() }',a)+len('it.string() }'); p.write_text(s[:a]+'''java.net.Socket().use { socket ->
                        socket.connect(java.net.InetSocketAddress("10.0.2.2", 31783), 4000)
                        socket.soTimeout = 4000
                        socket.getOutputStream().write((route + "\\n").toByteArray())
                        socket.getInputStream().bufferedReader().readLine()
                    }'''+s[b:]); p.with_name('Seed.kt').write_text('''package org.cointos.hub
import android.content.*
class Seed : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        context.preferences.edit().putString("server","https://fixture.invalid").putLong(ENABLED_AT,System.currentTimeMillis()).commit()
        context.syncAlerts()
    }
}
''')
PY
if [[ $1 == before ]]; then sed -i s/31783/31784/ app/src/main/java/org/cointos/hub/Mailbox.kt; fi
./gradlew assembleDebug
cp app/build/outputs/apk/debug/app-debug.apk "$TMPDIR/opencode/$1.apk"
