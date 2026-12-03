from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos.health_sidecar import read_pressure_zones


ZONE = """Node 0, zone   Normal
  pages free     120
        boost    5
        min      10
        low      20
        high     30
        spanned  1000
        present  950
        managed  900
  nr_zone_active_file 42
"""


class PressureZones(unittest.TestCase):
    def test_fixed_gauges_units_and_timestamp_without_other_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "zoneinfo"
            path.write_text(ZONE + ZONE.replace("Node 0", "Node 1"))
            with patch.object(Path, "open", wraps=path.open) as opened:
                result = read_pressure_zones(path)
            opened.assert_called_once_with("rb")
            self.assertEqual(len(result["zones"]), 2)
            self.assertEqual(result["zones"][0], {
                "node": 0, "zone": "Normal", "free": 120, "boost": 5,
                "min": 10, "low": 20, "high": 30, "spanned": 1000,
                "present": 950, "managed": 900,
            })
            self.assertEqual(result["zones"][1]["node"], 1)
            self.assertGreater(result["page_size_bytes"], 0)
            self.assertGreater(result["captured_at"], 0)
            self.assertFalse(result["partial"])

    def test_byte_and_zone_caps_and_zero_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "zoneinfo"
            path.write_text(ZONE * 3)
            for kwargs in ({"limit": 1}, {"max_bytes": len(ZONE) + 5},
                           {"limit": 0}, {"max_bytes": 0}):
                with self.subTest(kwargs=kwargs):
                    result = read_pressure_zones(path, **kwargs)
                    self.assertTrue(result["partial"])
                    self.assertTrue(result["truncated"])
                    self.assertLessEqual(len(result["zones"]), 1)
            path.write_text("Node 0, zone Normal\n pages free 123456\n")
            result = read_pressure_zones(path, max_bytes=32)
            self.assertNotIn("free", result["zones"][0])

    def test_missing_malformed_and_negative_gauges_are_not_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "zoneinfo"
            path.write_bytes(
                b"Node 0, zone Normal\n pages free -1\n low nonsense\n high 30\n"
                b" boost \xff\nNode broken\n min 99\n")
            result = read_pressure_zones(path)
            self.assertTrue(result["partial"])
            self.assertEqual(result["zones"], [{"node": 0, "zone": "Normal", "high": 30}])
            path.write_text("")
            self.assertTrue(read_pressure_zones(path)["partial"])
            missing = read_pressure_zones(path.parent / "absent")
            self.assertTrue(missing["unavailable"])
            self.assertTrue(missing["partial"])
            self.assertEqual(missing["zones"], [])

    def test_read_request_is_bounded_even_for_large_input(self):
        from io import BytesIO
        stream = BytesIO(ZONE.encode() * 1000)
        with patch.object(Path, "open", return_value=stream), \
             patch.object(stream, "read", wraps=stream.read) as read:
            result = read_pressure_zones(max_bytes=128)
        read.assert_called_once_with(129)
        self.assertTrue(result["truncated"])

    def test_permission_denial_keeps_evidence_explicitly_unavailable(self):
        with patch.object(Path, "open", side_effect=PermissionError):
            result = read_pressure_zones()
        self.assertTrue(result["partial"])
        self.assertTrue(result["unavailable"])
        self.assertFalse(result["truncated"])
        self.assertEqual(result["zones"], [])
