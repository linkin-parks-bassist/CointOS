---
status: green
revised_at: "2026-12-30T10:17:20+00:00"
---

Desktop keyboard and agent recording default to session-local WebRTC echo cancellation. When the stereo playback monitor is digitally silent the recorder forwards the original mic PCM unchanged. During playback the filter can remove wanted words. The paired measurements and exact byte check are in `.local/reports/dictation-echo-cancel-impl/`. This does not affect uploaded audio or Android.

On halomit `~/.local/bin/dictated` matches `scripts/dictation/dictated.patch` and the service includes this checkout on PYTHONPATH. To switch to the original raw recorder while `dictate status` says recording=no:

```sh
d=~/.config/systemd/user/dictate.service.d
mkdir -p "$d"
printf '[Service]\nEnvironment=DICTATE_AEC=0\n' > "$d/echo-cancel.conf"
systemctl --user daemon-reload
systemctl --user restart dictate.service
```

To re-enable, remove only `~/.config/systemd/user/dictate.service.d/echo-cancel.conf` and repeat the two systemctl commands while idle. Only the exact value `0` disables this route.

`cointos/dictation_aec.py` loads the monitor-mode module inside a per-recording pw-cli client. It targets the current default ALSA input and output by PipeWire serial. Only dictation targets the low-priority virtual source. The launcher waits up to 350 ms for PCM before cueing. Check `journalctl --user -u dictate.service` for “WebRTC capture active” or “using raw capture”. Missing links, route changes and unsupported defaults such as effects buses cause raw fallback. A transition can lose audio. Only playback through the monitored sink supplies a reference. Stopping capture releases the module without editing PipeWire configuration.
