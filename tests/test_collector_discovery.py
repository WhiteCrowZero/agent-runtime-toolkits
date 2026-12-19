import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

from agent_runtime_toolkits.collectors import discovery
from agent_runtime_toolkits.collectors.process_tree import process_memory, sample_process_tree
from agent_runtime_toolkits.collectors.session import summarize
from agent_runtime_toolkits.collectors.system import SensorPaths, system_sample


def process(pid, parent, created):
    item = Mock(pid=pid)
    item.ppid.return_value = parent
    item.create_time.return_value = created
    item.is_running.return_value = True
    return item


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)

    @patch.object(discovery.sys, "platform", "linux")
    @patch.object(discovery, "_visible", side_effect=AssertionError("global scan"))
    @patch.object(discovery, "_members", side_effect=[("/leaf", {10}), ("/other", {10})])
    def test_delegated_leaf_requires_matching_membership(self, members, visible):
        root = process(10, 1, 9)
        root.children.return_value = []
        with discovery.TreeDiscovery(root, delegated=Path("/sys/fs/cgroup/leaf")) as tree:
            self.assertEqual(tree.children(0), ([], {"method": "delegated_leaf"}))
            self.assertEqual(tree.children(1)[1]["fallback"], "group_changed")
            root.children.assert_called_once_with(recursive=True)

    def test_only_small_consistent_leaf_groups(self):
        (self.path / "10").mkdir()
        leaf = self.path / "leaf"
        leaf.mkdir()
        membership = self.path / "10/cgroup"
        membership.write_text("0::/leaf\n")
        (leaf / "cgroup.stat").write_text("nr_descendants 0\n")
        members = leaf / "cgroup.procs"
        members.write_text("10\n11\n11\n")
        self.assertEqual(discovery._members(10, self.path, self.path), ("/leaf", {10, 11}))
        for pids in ("11", "10\n0"):
            members.write_text(pids)
            with self.assertRaises(discovery._UnsafeScope):
                discovery._members(10, self.path, self.path)
        members.write_text("10")
        (leaf / "cgroup.stat").write_text("nr_descendants 1")
        with self.assertRaisesRegex(discovery._UnsafeScope, "nested"):
            discovery._members(10, self.path, self.path)
        for group in ("/", "/../leaf"):
            membership.write_text("0::" + group)
            with self.assertRaisesRegex(discovery._UnsafeScope, "no_local_group"):
                discovery._members(10, self.path, self.path)

    @patch.object(discovery.sys, "platform", "linux")
    @patch.object(discovery, "_visible")
    @patch.object(discovery, "_members")
    def test_tree_identity_audit_and_migration(self, members, visible):
        root = process(10, 1, 9)
        child = process(11, 10, 10)
        grandchild = process(12, 11, 11)
        sibling = process(13, 1, 12)
        older = process(14, 10, 5)
        reused = process(15, 10, 15)
        reused.is_running.return_value = False
        group = {10, 11, 12, 13, 14, 15, 16}
        members.return_value = ("/leaf", group)
        visible.return_value = {pid: pid for pid in group | {17}}
        tree = self.enterContext(discovery.TreeDiscovery(root))
        processes = {item.pid: item for item in (child, grandchild, sibling, older, reused)}

        def lookup(pid):
            if pid == 16:
                raise FileNotFoundError
            return processes[pid]

        with patch("psutil.Process", side_effect=lookup), \
                patch.object(discovery, "_parent_pid", side_effect=lambda p: lookup(p).ppid()), \
                patch.object(tree, "_audit", return_value={11}):
            self.assertTrue(tree.children(0)[1]["audit_started"])
            tree.pending.result(timeout=2)
            children, info = tree.children(200_000_000)
            self.assertEqual(children, [child, grandchild])
            self.assertTrue(info["audit_applied"])
            self.assertTrue(tree.children(5_000_000_000)[1]["audit_started"])
            tree.pending.result(timeout=2)
            members.return_value = ("/leaf", group - {11})
            visible.return_value = {**visible.return_value, 17: 99, 18: 100}
            processes.update({17: process(17, 10, 17), 18: process(18, 10, 18)})
            children, info = tree.children(5_200_000_000)
            self.assertEqual({item.pid for item in children}, {11, 12, 17, 18})
            self.assertEqual(info["reaudit"], "outside_membership")
            self.assertTrue(tree.children(5_400_000_000)[1]["audit_started"])
            members.return_value = ("/other", group)
            self.assertEqual(tree.children(5_600_000_000)[1]["fallback"], "group_changed")

    def test_slow_audit_never_blocks_or_queues_a_second_scan(self):
        root = process(10, 1, 9)
        child = process(11, 10, 10)
        started, release = Event(), Event()

        def audit(*args):
            started.set()
            if not release.wait(3):
                raise TimeoutError
            return {11}

        with patch.object(discovery.sys, "platform", "linux"), \
                patch.object(discovery, "_members", return_value=("/leaf", {10})), \
                patch.object(discovery, "_visible", return_value={10: 1, 11: 2}), \
                patch.object(discovery, "_parent_pid", return_value=10), \
                patch("psutil.Process", return_value=child), discovery.TreeDiscovery(root) as tree, \
                patch.object(tree, "_audit", side_effect=audit) as scan:
            try:
                self.assertTrue(tree.children(0)[1]["audit_started"])
                self.assertTrue(started.wait(1))
                first = tree.pending
                self.assertEqual(tree.children(6_000_000_000)[0], [])
                self.assertIs(tree.pending, first)
                self.assertFalse(first.done())
                scan.assert_called_once()
            finally:
                release.set()
            first.result(timeout=2)
            self.assertEqual(tree.children(6_200_000_000)[0], [child])

    @unittest.skipUnless(sys.platform == "linux", "Linux /proc")
    def test_real_thread_child_and_host_receipt(self):
        child = []
        def launch():
            child.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"]))

        worker = Thread(target=launch)
        worker.start()
        worker.join()
        proc = child[0]
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        pid = os.getpid()
        stop = Event()
        stop.wait = Mock(side_effect=[False, False, False])
        stop.is_set = Mock(side_effect=[False, False, False, True])
        path = self.path / "host"
        group = ("/leaf", {pid, proc.pid})
        with patch.object(discovery, "_members", side_effect=[group, group, PermissionError()]):
            sample_process_tree(pid, path, stop, 200, instance_id="tool-worker", diagnostic=True)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for row in rows:
            records = {p["pid"]: p for p in row["processes"]}
            self.assertEqual(records[proc.pid]["parent_pid"], pid)
            self.assertEqual(records[pid]["role"], "Replay")
            for key in ("pss_bytes", "uss_bytes", "rss_file_bytes", "swap_bytes", "thread_count",
                        "voluntary_switches", "involuntary_switches", "io", "minor_faults"):
                self.assertIsNotNone(records[pid][key])
        report = summarize(path, [], "host", 200, rows[0]["t_mono_ns"], rows[-1]["t_mono_ns"], diagnostic=True)
        self.assertEqual(report["discovery_methods"], {"cgroup_and_new_pids": 2, "global": 1})
        self.assertTrue(rows[0]["discovery"]["audit_started"])
        self.assertEqual(report["discovery_fallbacks"], {"PermissionError": 1})

    def test_status_counters_and_missing_rollup(self):
        (self.path / "1").mkdir()
        (self.path / "1/status").write_text("Threads: 3\nvoluntary_ctxt_switches: 0\n"
                                           "nonvoluntary_ctxt_switches: 4\nVmSwap: 1 kB\n")
        fields = process_memory(1, self.path, counters=True)
        self.assertEqual(fields["thread_count"], 3)
        self.assertEqual(fields["voluntary_switches"], 0)
        self.assertEqual(fields["involuntary_switches"], 4)
        self.assertEqual(fields["swap_bytes"], 1024)
        self.assertIsNone(fields["pss_bytes"])

    def test_refresh_paths_but_never_reuse_values(self):
        sensors = SensorPaths()
        temp = self.path / "class/thermal/thermal_zone0/temp"
        temp.parent.mkdir(parents=True)
        temp.write_text("41123")
        def sample():
            return system_sample(self.path, self.path, sensors=sensors)

        self.assertEqual(list(sample()["temperature_millidegrees_c"].values()), [41123])
        temp.write_text("0")
        zram = self.path / "block/zram0/mm_stat"
        zram.parent.mkdir(parents=True)
        zram.write_text("11 12 13 14")
        row = sample()
        self.assertEqual(list(row["temperature_millidegrees_c"].values()), [0])
        self.assertIsNone(row["zram"])
        sensors.refresh_at = 0
        self.assertEqual(sample()["zram"]["zram0"]["memory_used_bytes"], 13)
        temp.unlink()
        self.assertIsNone(sample()["temperature_millidegrees_c"])
