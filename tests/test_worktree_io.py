"""Regression checks for the storage accounting used by the benchmark."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "worktree_io", Path(__file__).resolve().parents[1] / "bench/worktree_io.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


class WorktreeIOTest(unittest.TestCase):
    def test_union_counts_shared_and_partial_extents_once(self):
        self.assertEqual(bench.union_bytes([(8, 16), (0, 12), (0, 12), (20, 24)]), 20)

    def test_overlap_counts_intersection_of_unions(self):
        self.assertEqual(bench.coverage_overlap([(0, 10), (2, 8)], [(4, 13)]), 6)

    def test_edit_updates_two_paths_with_distinct_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ["d0/f00000", "d1/f00001", "d2/f00002"]
            for relative in paths:
                path = root / relative
                path.parent.mkdir()
                path.write_bytes(b"fixture")
            bench.file_phase(root, "edit", paths)
            for index, relative in enumerate(paths):
                self.assertEqual((root / relative).read_bytes(),
                                 b"fixture" + (b"private edit" if index < 2 else b""))
