#!/bin/bash
set -eu
out=$(cd "$(dirname "$0")" && pwd)
cd "$out/../../../android"
export ANDROID_HOME=${ANDROID_HOME:-$HOME/Android/Sdk} JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
work=$(mktemp -d "$PWD/app/build/media.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/app"
cp -r gradle gradlew gradle.properties settings.gradle.kts debug.keystore "$work/"
cp -r app/src app/build.gradle.kts "$work/app/"
main=$work/app/src/main
mkdir -p "$main/assets"
cp "$out/history.json" "$out/hub.png" "$main/assets/"
cp "$out/MediaActivity.kt" "$main/java/org/cointos/hub/"
sed -i 's/applicationId = "org.cointos.hub"/applicationId = "org.cointos.hub.mediatest"/' "$work/app/build.gradle.kts"
sed -i 's/\.MainActivity/org.cointos.hub.MediaActivity/' "$main/AndroidManifest.xml"
(cd "$work" && ./gradlew assembleDebug)
cp "$work/app/build/outputs/apk/debug/app-debug.apk" app/build/media-fixture.apk
