"""Offline regression cases for v1.1.1."""

import asyncio
import csv
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
from zagor import history, linux, metrics, smart, ui
from zagor.config import options
from zagor.state import Monitor


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "2025-01-01.csv"

    def test_history_skips_only_the_invalid_utf8_record(self):
        now = datetime(2025, 1, 1, 12).astimezone()
        header = (",".join(metrics.FIELDS) + "\r\n").encode()
        prefix = f"{now.isoformat()},2,sda,".encode()
        suffix = b",1,0,1,0,2,,0,1,2097152,0\r\n"
        valid = prefix + "Disk \ufffd".encode() + suffix
        for bad in (b"\xff\n", prefix + b"bad\xffmodel" + suffix):
            with self.subTest(bad=bad):
                original = header + valid + bad + valid
                self.log.write_bytes(original)
                result = history.summarize(self.root, "sda", 3, now, Event())
                self.assertEqual((result["samples"], result["skipped"]), (2, 1))
                self.assertEqual(result["read_bytes"], 4194304)
                self.assertEqual(self.log.read_bytes(), original)

    def test_legacy_multiline_model_does_not_consume_next_sample(self):
        now = datetime(2025, 1, 1, 12).astimezone()
        with history.open_csv(self.log, "a") as out:
            writer = csv.writer(out)
            writer.writerow(metrics.FIELDS)
            for model in ("legacy\nmodel", "valid"):
                writer.writerow(
                    [
                        now.isoformat(),
                        2,
                        "sda",
                        model,
                        1,
                        0,
                        1,
                        0,
                        2,
                        "",
                        0,
                        1,
                        2097152,
                        0,
                    ]
                )
        original = self.log.read_bytes()
        result = history.summarize(self.root, "sda", 3, now, Event())
        self.assertEqual((result["samples"], result["skipped"]), (1, 2))
        self.assertEqual(self.log.read_bytes(), original)

    def test_logger_append_and_history_roundtrip(self):
        now = datetime(2025, 1, 1, 12).astimezone()
        with history.open_csv(self.log, "a") as out:
            csv.writer(out).writerow(metrics.FIELDS)
        with history.open_csv(self.log, "a") as out:
            self.assertGreater(out.tell(), 0)
            out.write("x" * (history.MAX_LINE * 2) + "\n")
            csv.writer(out).writerow(
                [
                    now.isoformat(),
                    2,
                    "sda",
                    "HDD, 1",
                    1,
                    0,
                    1,
                    0,
                    2,
                    "",
                    0,
                    1,
                    2097152,
                    0,
                ]
            )
            out.write("partial")
        result = history.summarize(self.root, "sda", 3, now, Event())
        self.assertEqual(
            (result["samples"], result["skipped"], result["read_bytes"]),
            (1, 2, 2097152),
        )

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux file semantics")
    def test_no_follow_or_fifo(self):
        target = self.root / "existing"
        target.write_text("preserve")
        self.log.symlink_to(target)
        for mode in ("a", "r"):
            with self.assertRaises(OSError):
                history.open_csv(self.log, mode)
        self.assertEqual(target.read_text(), "preserve")
        os.mkfifo(self.root / "pipe")
        with self.assertRaises(OSError):
            history.open_csv(self.root / "pipe", "a")
        with self.assertRaises(OSError):
            history._regular_file(str(self.log), os.O_WRONLY | os.O_APPEND)

    def test_invalid_logger_limits(self):
        main = runpy.run_path(str(BIN / "disk-io-logger"))["main"]
        for bad in ("nan", "inf", "1e100", "0"):
            with (
                patch.object(
                    sys,
                    "argv",
                    ["logger", "--interval", bad, "--directory", str(self.root)],
                ),
                patch.object(linux, "legacy_snapshot", side_effect=AssertionError),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                main()

    def test_legacy_samples(self):
        stats = self.root / "diskstats"
        stats.write_text(
            "short\n8 0 sda 1\n8 0 sda bad "
            + "0 " * 10
            + "\n"
            + "".join(
                f"8 0 {name} " + "0 " * 11 + "\n"
                for name in ("sda", "sdb", "vda", "sda1")
            )
        )
        for name in ("sda", "sdb", "vda"):
            (self.root / name).mkdir()
            (self.root / name / "size").write_text("100")
        with patch.object(linux, "SYS", self.root), patch.object(linux, "PROC", stats):
            io_tool = runpy.run_path(str(BIN / "disk-io"))
            _, before = io_tool["snapshot"](set())
            self.assertEqual(set(before), {"sda", "sdb"})
            self.assertEqual(set(linux.legacy_snapshot()), {"sda", "sdb", "vda"})
            (self.root / "sda" / "diskseq").write_text("2")
            _, after = io_tool["snapshot"]({"sda"})
            self.assertEqual(set(after), {"sda"})
            self.assertIsNone(metrics.delta(before["sda"], after["sda"], 2))
            out = io.StringIO()
            with (
                redirect_stdout(out),
                patch.object(Path, "read_text", return_value="Test\x1b]model"),
            ):
                io_tool["draw"](after, after, 2)
            self.assertIn("Test ]model", out.getvalue())

    def test_config_precedence(self):
        path = self.root / "settings.ini"
        path.write_text(
            "[monitor]\ninclude=sda,sdb\nexclude=sda\ninterval=8\nsmart_interval=60\ncolor=yes\n"
        )
        args = ["--config", str(path)]
        cfg = options(args)
        self.assertEqual(cfg.include - cfg.exclude, {"sdb"})
        cfg = options(
            args
            + [
                "--device",
                "sda",
                "--device",
                "nvme0n1",
                "--interval",
                "0.2",
                "--no-color",
            ]
        )
        self.assertEqual(cfg.include, {"sda", "nvme0n1"})
        self.assertFalse(cfg.exclude or cfg.color)
        self.assertEqual((cfg.interval, cfg.smart_interval), (0.2, 60))
        with patch.object(Path, "open", side_effect=FileNotFoundError):
            defaults = vars(options([]))
        example = vars(options(["--config", str(BIN.parent / "config.ini.example")]))
        self.assertEqual(defaults, {**example, "config": None})

    def test_disk_temps_boundary(self):
        main = runpy.run_path(str(BIN / "disk-temps"))["main"]
        documents = [
            {"temperature": None},
            [],
            {"temperature": {"current": True}},
            {"temperature": {"current": float("nan")}},
            {"temperature": {"current": 29}, "model_name": "Test\x1b]control"},
        ]
        out = io.StringIO()
        with (
            patch.object(sys, "argv", ["disk-temps", "--no-color"]),
            patch("glob.glob", side_effect=[[f"/dev/sd{x}" for x in "abcde"], []]),
            patch.object(Path, "read_text", return_value="1"),
            patch(
                "subprocess.run",
                side_effect=[Mock(stdout=json.dumps(doc)) for doc in documents],
            ),
            redirect_stdout(out),
        ):
            self.assertEqual(main(), 0)
        self.assertNotIn("\x1b", out.getvalue())
        self.assertIn("Test ]control", out.getvalue())
        self.assertIn("Disks: 1", out.getvalue())


class SmartBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_bit_survives_optional_corruption(self):
        for payload in (
            b"[]",
            b"not-json",
            b'{"smart_status":{"passed":false},"temperature":null}',
        ):
            proc = Mock(
                returncode=8, communicate=AsyncMock(return_value=(payload, None))
            )
            with patch("asyncio.create_subprocess_exec", return_value=proc):
                result = await smart.query("sda", Mock(skip_sleeping=False, timeout=1))
            self.assertEqual(result["status"], "CRITICAL")
            self.assertIsNone(result["temperature_c"])
        self.assertIs(result["passed"], False)

    def test_partial_protocol_data(self):
        for fields in (
            {
                "ata_smart_attributes": {
                    "table": [
                        None,
                        {"name": []},
                        {"name": "Current_Pending_Sector", "raw": {"value": 2}},
                    ]
                }
            },
            {
                "scsi_error_counter_log": {"write": None},
                "scsi_grown_defect_list": 1,
                "scsi_self_test_0": [],
            },
            {
                "nvme_smart_health_information_log": {"media_errors": 2},
                "nvme_self_test_log": {"table": [None]},
            },
        ):
            data = dict(
                fields,
                power_on_time=None,
                temperature={"current": float("inf")},
                wwn=None,
                smart_status={"passed": True},
            )
            result = smart.parse(data, 0)
            self.assertEqual(result["status"], "WARNING")
            self.assertIsNone(result["temperature_c"])
            json.dumps(result, allow_nan=False)


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(
            history=None,
            interval=2,
            smart_interval=45,
            discovery_interval=15,
            warning=45,
            critical=55,
        )
        self.m = Monitor(self.cfg)
        self.addAsyncCleanup(self.m.close)
        self.devices = {"sda": (1, {})}
        for target, value in (
            ("discover", lambda cfg: self.devices.copy()),
            ("inspect_device", self.devices.get),
            ("sample", lambda devices, *_: ({}, {k: {} for k in devices})),
        ):
            mock = patch.object(linux, target, side_effect=value)
            mock.start()
            self.addCleanup(mock.stop)

    async def test_slow_history_is_displayed(self):
        with patch("zagor.state.summarize", return_value={"samples": 12}) as worker:
            key = ("sda", 0)
            self.assertIsNone(self.m.history(key, 1))
            await self.m.history_task
            self.assertEqual(self.m.history(key, 100), {"samples": 12})
            self.assertEqual(worker.call_count, 1)

    async def test_overdue_after_pause_and_stale_error(self):
        with patch.object(
            smart,
            "query",
            side_effect=[
                smart.parse({"smart_status": {"passed": False}}, 0),
                smart.unavailable("timeout"),
            ],
        ):
            self.m.tick(1)
            await self.m.tasks["sda"]
            self.m.tick(100)
            self.assertIn("sda", self.m.tasks)
            await self.m.tasks["sda"]
            self.m.tick(101)
            result = self.m.health["sda"]
            self.assertEqual(
                (result["status"], result["freshness"]), ("CRITICAL", "STALE")
            )

    async def test_late_result_after_replacement(self):
        async def late(*args):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return smart.parse({"smart_status": {"passed": False}}, 0)

        with patch.object(smart, "query", side_effect=late):
            self.m.tick(1)
            await asyncio.sleep(0)
            self.devices["sda"] = (2, {})
            self.m.tick(17)
            await self.m.tasks["sda"]
            self.m.tick(18, poll=False)
            self.assertFalse(self.m.health or self.m.due)

    async def test_64_devices_progress_and_cleanup(self):
        self.devices.update({f"nvme{i}n1": (i, {}) for i in range(63)})
        waiting = asyncio.Event()
        seen = []

        async def query(name, cfg):
            seen.append(name)
            if name == "sda":
                await waiting.wait()
            return smart.unavailable("mock")

        with patch.object(smart, "query", side_effect=query):
            for _ in range(66):
                self.m.tick(1)
                self.assertLessEqual(len(self.m.tasks), 2)
                await asyncio.sleep(0)
            self.assertEqual(set(seen), set(self.devices))
            self.assertEqual(len(seen), 64)
            self.assertEqual(len(self.m.health), 63)
            await self.m.close()
            self.assertTrue(all(task.done() for task in self.m.tasks.values()))

    async def test_concurrent_real_children_timeout_and_success(self):
        self.devices["sdb"] = (2, {})
        self.cfg.skip_sleeping = False
        self.cfg.timeout = 2
        launch = asyncio.create_subprocess_exec
        children = []

        async def spawn(*args, **kwargs):
            script = (
                "import time; time.sleep(30)"
                if args[-1] == "/dev/sda"
                else "print("
                + repr(json.dumps({"smart_status": {"passed": True}}))
                + ")"
            )
            child = await launch(sys.executable, "-c", script, **kwargs)
            children.append(child)
            return child

        with patch("asyncio.create_subprocess_exec", side_effect=spawn):
            self.m.tick(1)
            await asyncio.wait_for(asyncio.gather(*self.m.tasks.values()), 8)
            self.m.tick(4, poll=False)
            self.assertEqual(self.m.health["sda"]["error"], "SMART timeout")
            self.assertEqual(self.m.health["sdb"]["status"], "PASSED")
            self.assertTrue(all(child.returncode is not None for child in children))

    def test_all_sort_orders_missing_last(self):
        self.m.devices = {"sda": (1, {}), "sdb": (2, {})}
        self.m.health["sdb"] = smart.parse(
            {"temperature": {"current": 40}, "smart_status": {"passed": False}}, 0
        )
        self.m.io["sdb"] = dict(
            util_pct=0, read_mib_s=0, write_mib_s=1, write_await_ms=5
        )
        state = ui.State()
        for index in range(1, 6):
            state.sort = index
            for state.reverse in (False, True):
                self.assertEqual(state.visible(self.m.rows())[0]["device"], "sdb")
