#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/app"
cp -r gradle gradlew gradle.properties settings.gradle.kts debug.keystore "$work/"
cp -r app/src app/build.gradle.kts "$work/app/"
cp ime-test/ImeActivity.kt "$work/app/src/main/java/org/cointos/hub/"
sed -i 's/applicationId = "org.cointos.hub"/applicationId = "org.cointos.hub.imetest"/' "$work/app/build.gradle.kts"
sed -i 's/\.MainActivity/org.cointos.hub.ImeActivity/' "$work/app/src/main/AndroidManifest.xml"
(cd "$work" && ./gradlew assembleDebug)
mkdir -p app/build/ime-test
cp "$work/app/build/outputs/apk/debug/app-debug.apk" app/build/ime-test/fixture.apk
