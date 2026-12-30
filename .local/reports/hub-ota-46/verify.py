"""Run from the checkout containing the built APK, after publication."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

base = "https://halomit.tail4e6fb2.ts.net/dashboard/chat/app/"
local = Path("android/app/build/outputs/apk/debug/app-debug.apk").read_bytes()
expected = dict(versionCode=46, versionName="0.43", size=len(local),
                sha256=sha256(local).hexdigest())


def fetch(path):
    with urlopen(base + path, timeout=20) as response:
        data = response.read()
        print(response.url, "HTTP", response.status, len(data), "bytes")
        assert response.url == base + path and response.status == 200
        return data


print(datetime.now(timezone.utc).isoformat())
manifest = json.loads(fetch("version"))
print(json.dumps(manifest))
assert manifest == expected == json.loads(Path(__file__).with_name("version.json").read_text())
download = fetch("download")
for name, data in [("local", local), ("HTTPS", download)]:
    print(name, len(data), "bytes SHA-256", sha256(data).hexdigest())
    assert len(data) == manifest["size"] and sha256(data).hexdigest() == manifest["sha256"]
assert local == download
print("Manifest matches. Download byte-identical to local APK.")

sdk = Path(os.environ.get("ANDROID_HOME", Path.home() / "Android/Sdk"))
with NamedTemporaryFile(suffix=".apk") as apk:
    apk.write(download)
    apk.flush()
    result = subprocess.check_output([
        sdk / "build-tools/37.0.0/apksigner", "verify", "--verbose",
        "--print-certs", apk.name
    ], text=True)
print(result, end="")
assert "Verified using v2 scheme (APK Signature Scheme v2): true" in result.splitlines()
assert "V2 Signer: certificate SHA-256 digest: 5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91" in result.splitlines()
