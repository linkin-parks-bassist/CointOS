"""Tests for cointos.dictation_aec digital-silence wedge detection and recovery."""
import os
import struct
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from cointos import dictation_aec as aec


def _pipe_proc(payload: bytes):
    r_fd, w_fd = os.pipe()

    def writer():
        try:
            view = memoryview(payload)
            off = 0
            while off < len(view):
                off += os.write(w_fd, view[off:off + 8192])
        except BrokenPipeError:
            pass
        finally:
            os.close(w_fd)

    threading.Thread(target=writer, daemon=True).start()
    return SimpleNamespace(stdout=os.fdopen(r_fd, 'rb', buffering=0))


class DictationAecTests(unittest.TestCase):
    def _run_forward(self, raw_bytes, ref_bytes, proc_bytes, *, detect_wedge=True):
        out_r, out_w = os.pipe()
        p_raw = _pipe_proc(raw_bytes)
        p_ref = _pipe_proc(ref_bytes)
        p_proc = _pipe_proc(proc_bytes)
        try:
            try:
                aec.forward(p_raw, p_ref, p_proc, lambda: True, detect_wedge=detect_wedge, output_fd=out_w)
            finally:
                os.close(out_w)
                captured = b''
                while chunk := os.read(out_r, 65536):
                    captured += chunk
                os.close(out_r)
            return captured
        finally:
            for proc in (p_raw, p_ref, p_proc):
                proc.stdout.close()

    def test_cold_wake_transient_then_zero_wedge_raises_for_reconnect(self):
        # Reproduce 15:41 signature: 1 initial non-zero pop (9407) followed by 40 exact zero blocks.
        transient = struct.pack('<h', 9407) + b'\x00' * 318
        n_zero = aec.ZERO_WEDGE_BLOCKS
        raw = transient + (aec.ZERO_BLOCK * n_zero)
        ref = b'\x00' * (3840 * (n_zero + 1))
        proc = b'\x00' * (320 * (n_zero + 1))
        with self.assertRaises(aec.DigitalSilenceWedge):
            self._run_forward(raw, ref, proc, detect_wedge=True)

    def test_muted_mic_after_reconnect_does_not_loop(self):
        n_zero = aec.ZERO_WEDGE_BLOCKS + 5
        raw = aec.ZERO_BLOCK * n_zero
        ref = b'\x00' * (3840 * n_zero)
        proc = aec.ZERO_BLOCK * n_zero
        with self.assertRaises(RuntimeError) as ctx:
            self._run_forward(raw, ref, proc, detect_wedge=False)
        self.assertIn('capture ended', str(ctx.exception))

    def test_webrtc_zero_wedge_during_playback_falls_back_to_live_raw(self):
        live_raw = struct.pack('<h', 1200) * 160
        ref_nz = struct.pack('<f', 0.25) * 960
        n = aec.ZERO_WEDGE_BLOCKS + 2
        out_r, out_w = os.pipe()
        p_raw = _pipe_proc(live_raw * n)
        p_ref = _pipe_proc(ref_nz * n)
        p_proc = _pipe_proc(aec.ZERO_BLOCK * n)
        try:
            with self.assertRaises(RuntimeError):
                aec.forward(p_raw, p_ref, p_proc, lambda: True, detect_wedge=True, output_fd=out_w)
            os.close(out_w)
            captured = b''
            while chunk := os.read(out_r, 65536):
                captured += chunk
            os.close(out_r)
        finally:
            for proc in (p_raw, p_ref, p_proc):
                proc.stdout.close()
        # Once processed hits ZERO_WEDGE_BLOCKS zeros while raw is live, forward emits live_raw.
        self.assertEqual(captured[-320:], live_raw)

    def test_main_reconnects_once_on_digital_silence_wedge(self):
        calls = []

        def fake_filtered(command, *, attempt=0, detect_wedge=True):
            calls.append((attempt, detect_wedge))
            if attempt == 0:
                raise aec.DigitalSilenceWedge('mic stream wedged to digital silence')

        with mock.patch.object(aec, 'filtered', side_effect=fake_filtered):
            aec.main(['pw-record', '-'])
        self.assertEqual(calls, [(0, True), (1, False)])


if __name__ == '__main__':
    unittest.main()
