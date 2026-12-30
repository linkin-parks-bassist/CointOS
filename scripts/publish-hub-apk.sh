#!/usr/bin/env bash
# Usage: scripts/publish-hub-apk.sh [--force] SERVICE_ROOT [VERSION_CODE VERSION_NAME]
set -euo pipefail
umask 077
force=0
positional=()
for arg in "$@"; do
    case "$arg" in
        --force) force=1 ;;
        *) positional+=("$arg") ;;
    esac
done
set -- ${positional[@]+"${positional[@]}"}
if [[ $# != 1 && $# != 3 ]]; then
    echo "Usage: $0 [--force] SERVICE_ROOT [VERSION_CODE VERSION_NAME]" >&2
    exit 2
fi
dest=${1:?service root required}/hub-app
mkdir -p "$dest"
stage=$(mktemp -d "$dest/.publish.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
cp "$(dirname "$0")/../android/app/build/outputs/apk/debug/app-debug.apk" "$stage/"
if [[ $# == 1 ]]; then
    sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}}
    aapt=${AAPT2:-$(command -v aapt2 || printf '%s\n' "$sdk"/build-tools/*/aapt2 | sort -V | tail -1)}
    "$aapt" dump badging "$stage/app-debug.apk" > "$stage/badging"
fi
python3 - "$stage" "$dest" "$force" "${@:2}" <<'PY'
import hashlib
import json
import re
import sys
from pathlib import Path

stage = Path(sys.argv[1])
dest = Path(sys.argv[2])
force = sys.argv[3] == '1'
if len(sys.argv) == 6:
    code, name = sys.argv[4:]
else:
    package = next(line for line in (stage / 'badging').read_text().splitlines() if line.startswith('package:'))
    fields = dict(re.findall(r"(\w+)='([^']*)'", package))
    code, name = fields['versionCode'], fields['versionName']
code = int(code)
published = dest / 'version.json'
if published.exists() and not force:
    try:
        current = int(json.loads(published.read_text())['versionCode'])
    except (OSError, ValueError, KeyError, TypeError):
        current = None
    if current is not None and code <= current:
        sys.exit(f'publish-hub-apk.sh: refusing to publish versionCode {code}: the published manifest already has '
                 f'versionCode {current}; bump versionCode in android/app/build.gradle.kts or pass --force')
with (stage / 'app-debug.apk').open('rb') as apk:
    digest = hashlib.file_digest(apk, 'sha256').hexdigest()
manifest = dict(versionCode=code, versionName=name, size=(stage / 'app-debug.apk').stat().st_size,
                sha256=digest)
(stage / 'version.json').write_text(json.dumps(manifest) + '\n')
PY
# Only expose metadata after its complete APK is in place.
exec 9<"$dest"
flock 9
mv "$stage/app-debug.apk" "$dest/"
mv "$stage/version.json" "$dest/"
cat "$dest/version.json"
