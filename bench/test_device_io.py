import unittest

from device_io import delta, linux_stats, mac_stats, validate


class DeviceIoTests(unittest.TestCase):
    def test_linux_uses_512_byte_sectors_and_completed_ops(self):
        self.assertEqual(linux_stats("3 9 64 0 2 5 2048 0 0 0 0"),
                         {"read_bytes": 32768, "read_ops": 3,
                          "write_bytes": 1048576, "write_ops": 2})

    def test_mac_matches_the_whole_disk_not_the_partition(self):
        stats = {"Bytes (Read)": 12, "Operations (Read)": 3,
                 "Bytes (Write)": 24, "Operations (Write)": 6}
        registry = [
            {"Statistics": stats, "IORegistryEntryChildren": [
                {"BSD Name": "disk8", "Whole": False}]},
            {"Statistics": stats, "IORegistryEntryChildren": [
                {"BSD Name": "disk8", "Whole": True}]},
        ]
        self.assertEqual(mac_stats(registry, "disk8")["write_ops"], 6)
        with self.assertRaises(ValueError):
            mac_stats(registry, "disk9")

    def test_virtual_disk_does_not_charge_parent_device(self):
        keys = ("Bytes (Read)", "Operations (Read)", "Bytes (Write)", "Operations (Write)")
        virtual = {"Statistics": dict.fromkeys(keys, 7), "IORegistryEntryChildren": [
            {"BSD Name": "disk5", "Whole": True}]}
        physical = {"Statistics": dict.fromkeys(keys, 100), "IORegistryEntryChildren": [
            {"BSD Name": "disk0", "Whole": True, "IORegistryEntryChildren": [virtual]}]}
        self.assertEqual(mac_stats([physical], "disk5")["read_bytes"], 7)
        self.assertEqual(mac_stats([physical], "disk0")["read_bytes"], 100)

    def test_detects_counter_reset(self):
        before = linux_stats("3 0 64 0 2 0 2048")
        with self.assertRaises(RuntimeError):
            delta(before, linux_stats("2 0 64 0 2 0 2048"))

    def test_pair_requires_same_payload(self):
        result = {"fixture": {"pairs": 1}, "runs": [
            {"pair": 0, "arm": "git", "checkout_sha256": ["a"]},
            {"pair": 0, "arm": "strata", "checkout_sha256": ["b"]},
        ]}
        with self.assertRaises(RuntimeError):
            validate(result)


if __name__ == "__main__":
    unittest.main()
