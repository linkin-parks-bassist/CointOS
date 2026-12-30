---
status: green
revised_at: "2026-12-30T10:07:37+00:00"
---

Desktop keyboard and agent recording use raw capture by default. The experimental WebRTC route can suppress wanted speech, including negations, so check the paired WER and latency evidence in `.local/reports/dictation-echo-cancel-impl/` before enabling it. It does not affect uploaded audio or Android.

On halomit the installed `~/.local/bin/dictated` matches `scripts/dictation/dictated.patch` and the service includes this checkout on PYTHONPATH. When `dictate status` says recording=no, enable with:

```sh
d=~/.config/systemd/user/dictate.service.d
mkdir -p "$d"
printf '[Service]\nEnvironment=DICTATE_AEC=1\n' > "$d/echo-cancel.conf"
systemctl --user daemon-reload
systemctl --user restart dictate.service
```

To roll back, remove only `~/.config/systemd/user/dictate.service.d/echo-cancel.conf` and repeat the two systemctl commands while idle. Only the exact value `1` enables the route.

`cointos/dictation_aec.py` loads the monitor-mode module inside a per-recording pw-cli client. It targets the current default ALSA input and output by PipeWire serial. Only dictation targets the low-priority virtual source. The launcher waits up to 350 ms for PCM before cueing. Check `journalctl --user -u dictate.service` for “WebRTC capture active” or “using raw capture”. Missing links, route changes and unsupported defaults such as effects buses cause raw fallback. A transition can lose audio. Only playback through the monitored sink supplies a reference. Stopping capture releases the module without editing PipeWire configuration.
