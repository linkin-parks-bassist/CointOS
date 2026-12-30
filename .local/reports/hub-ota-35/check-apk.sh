#!/usr/bin/env bash
set -euo pipefail
sdk=${ANDROID_HOME:-$HOME/Android/Sdk}/build-tools/37.0.0
apk=android/app/build/outputs/apk/debug/app-debug.apk
cert=5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91
for previous in .local/reports/hub-ota-publish/endpoint.txt .local/reports/hub-ota-{32,33,34}/apk.txt; do
    grep -qF "certificate SHA-256 digest: $cert" "$previous"
done
"$sdk/aapt2" dump badging "$apk" | grep "^package: name='org.cointos.hub' versionCode='35' versionName='0.32'"
for file in "$apk" "$@"; do
    cmp "$apk" "$file"
    sha256sum "$file"
    signatures=$("$sdk/apksigner" verify --print-certs "$file")
    echo "$signatures"
    grep -qF "certificate SHA-256 digest: $cert" <<< "$signatures"
done
