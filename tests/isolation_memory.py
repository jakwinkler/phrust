"""Small Linux checks for bench/isolation_memory.py. Run with python3 -B tests/isolation_memory.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench import isolation_memory as memory


def stat(parent, start, state="R"):
    fields = [state, parent] + [0] * 18
    fields[11:15] = [3, 5, 7, 11]
    fields[17] = 1
    fields[19] = start
    return ("1 (name with ) spaces) " + " ".join(map(str, fields))).encode()


ROLLUP = b"""Rss: 100 kB
Pss: 60 kB
Pss_Anon: 46 kB
Private_Clean: 12 kB
Private_Dirty: 18 kB
Swap: 8 kB
SwapPss: 4 kB
"""


def files(*parents):
    proc = {}
    for pid, parent in enumerate(parents, 1):
        proc[f"/proc/{pid}/stat"] = stat(parent, pid * 10)
        proc[f"/proc/{pid}/smaps_rollup"] = ROLLUP
        proc[f"/proc/{pid}/task/{pid}/children"] = " ".join(
            str(i) for i, owner in enumerate(parents, 1) if owner == pid
        ).encode()
    return proc


class SamplerTests(unittest.TestCase):
    def test_optional_process_rows_preserve_pool_ownership_and_totals(self):
        proc = files(0, 1, 1, 2, 3)
        with (patch.object(memory, "_read", proc.__getitem__),
              patch.object(memory.time, "monotonic", return_value=0)):
            default = memory.sample(1, expected_children=2)
            result = memory.sample(1, expected_children=2, include_processes=True)
        self.assertTrue(result["complete"])
        self.assertNotIn("processes", default)
        processes = result.pop("processes")
        self.assertEqual(result, default)
        self.assertEqual(set(processes), {1, 2, 3, 4, 5})
        self.assertEqual(processes[1]["role"], "master")
        self.assertEqual(processes[2]["role"], "zygote")
        self.assertEqual(processes[4], {"parent": 2, "start": 40, "role": "child",
                                        "pss_kib": 60, "uss_kib": 30, "rss_kib": 100,
                                        "swap_pss_kib": 4})
        self.assertEqual(processes[5]["parent"], 3)
        for key in memory.MEMORY:
            self.assertEqual(sum(row[key] for row in processes.values()), result[key])

    def test_accounting_for_fpm_and_nginx(self):
        proc = files(0, 1, 1, 0, 4)
        with patch.object(memory, "_read", proc.__getitem__):
            result = memory.sample(1, kind="fpm", extra_roots={4: "nginx"}, expected_children=2)
        self.assertTrue(result["complete"])
        self.assertEqual(result["children"], [[2, 20], [3, 30]])
        self.assertEqual(result["roles"]["nginx_worker"]["sampled"], 1)
        self.assertEqual(result["roles"]["fpm_worker"]["pss_kib"], 120)
        self.assertEqual(result["sampled"], 5)
        self.assertEqual([result[k] for k in memory.MEMORY], [300, 150, 500, 20])
        self.assertEqual(result["cpu_ticks"], 5 * (3 + 5 + 7 + 11))
        self.assertEqual(result["waited_ticks"], 5 * (7 + 11))
        json.dumps(result, allow_nan=False)

    def test_pid_reuse_during_rollup_invalidates_child(self):
        proc = files(0, 1, 2)

        def read(path):
            if path == "/proc/3/smaps_rollup":
                proc["/proc/3/stat"] = stat(2, 31)
            return proc[path]

        with patch.object(memory, "_read", read):
            result = memory.sample(1, expected_children=1, include_processes=True)
        self.assertFalse(result["complete"])
        self.assertNotIn(3, result["processes"])
        self.assertEqual(result["children"], [[3, 30]])
        self.assertEqual(result["departed"], 1)
        self.assertEqual(result["arrived"], 1)
        self.assertEqual(result["roles"]["child"]["sampled"], 0)
        self.assertEqual(result["pss_kib"], 120)

    def test_change_after_last_measurement_marks_full_coverage_unstable(self):
        proc = files(0, 1, 2, 2)
        proc["/proc/2/task/2/children"] = b"3"

        def read(path):
            if path == "/proc/3/smaps_rollup":
                proc["/proc/2/task/2/children"] = b"4"
            return proc[path]

        with patch.object(memory, "_read", read):
            result = memory.sample(1, expected_children=1)
        self.assertEqual(result["sampled"], result["expected"])
        self.assertEqual((result["departed"], result["arrived"]), (1, 1))
        self.assertFalse(result["complete"])

    def test_unavailable_rollups_and_missing_workers_never_count_as_complete(self):
        proc = files(0, 1, 2, 2)

        def read(path):
            if path == "/proc/3/smaps_rollup":
                raise PermissionError
            if path == "/proc/4/smaps_rollup":
                raise ProcessLookupError
            return proc[path]

        with patch.object(memory, "_read", read):
            result = memory.sample(1, expected_children=3, include_processes=True)
        self.assertFalse(result["complete"])
        self.assertEqual(set(result["processes"]), {1, 2})
        self.assertEqual(result["sampled"], 2)
        self.assertEqual(result["expected"], 4)
        self.assertEqual(result["errors"]["permission_denied"], 1)
        self.assertEqual(result["errors"]["slot_count"], 1)

    def test_budget_stops_additional_reads(self):
        with patch.object(memory.time, "monotonic", side_effect=[0, 1, 1, 1]):
            with patch.object(memory, "_read") as read:
                result = memory.sample(1, budget_ms=1)
        self.assertTrue(result["timed_out"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["departed"])
        read.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux procfs")
    def test_real_tree_including_a_child_owned_by_a_supervisor_thread(self):
        ready, done = threading.Event(), threading.Event()
        identities = []

        def start():
            program = """
import subprocess, sys
with subprocess.Popen([sys.executable, "-B", "-c", "import sys; sys.stdin.read()"],
                      stdin=subprocess.PIPE) as worker:
    print(worker.pid, flush=True)
    sys.stdin.read()
    worker.communicate(timeout=5)
"""
            with subprocess.Popen([sys.executable, "-B", "-c", program],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as zygote:
                identities.extend([zygote.pid, int(zygote.stdout.readline())])
                ready.set()
                done.wait(5)
                zygote.communicate(timeout=5)

        thread = threading.Thread(target=start)
        thread.start()
        try:
            self.assertTrue(ready.wait(5))
            result = memory.sample(os.getpid(), expected_children=1)
            self.assertTrue(result["complete"], result)
            self.assertEqual(result["children"][0][0], identities[1])
            self.assertEqual(result["sampled"], 3)
            self.assertGreater(result["roles"]["child"]["uss_kib"], 0)
            self.assertGreaterEqual(result["rss_kib"], result["pss_kib"])
        finally:
            done.set()
            thread.join(6)


if __name__ == "__main__":
    unittest.main()
