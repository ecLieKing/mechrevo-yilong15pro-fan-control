"""Tests for the Windows D3DKMT GPU temperature reader."""

from __future__ import annotations

import os
import unittest

import gpu_temp


class GpuTemperatureTests(unittest.TestCase):
    def test_deci_celsius_conversion(self):
        self.assertEqual(gpu_temp._deci_to_celsius(401), 40)
        self.assertEqual(gpu_temp._deci_to_celsius(390), 39)
        self.assertEqual(gpu_temp._deci_to_celsius(0), 0)
        self.assertEqual(gpu_temp._deci_to_celsius(65535), 0)
        self.assertEqual(gpu_temp._deci_to_celsius(None), 0)

    def test_two_fixed_slots_and_zero_when_absent(self):
        self.assertEqual(gpu_temp._slot_temperatures([401, 390]), (40, 39))
        self.assertEqual(gpu_temp._slot_temperatures([401]), (40, 0))
        self.assertEqual(gpu_temp._slot_temperatures([]), (0, 0))
        self.assertEqual(gpu_temp._slot_temperatures([0, 450]), (0, 45))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_native_reader_returns_two_integers(self):
        temps = gpu_temp.read_gpu_temperatures()
        self.assertEqual(len(temps), 2)
        self.assertTrue(all(isinstance(v, int) and 0 <= v <= 150 for v in temps))


if __name__ == "__main__":
    unittest.main()
