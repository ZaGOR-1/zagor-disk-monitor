"""Synthetic devices only. No real SMART commands or host disk statistics."""

import asyncio
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, Mock, patch

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
from zagor import linux, smart, ui
from zagor.config import options
from zagor.history import summarize
from zagor.metrics import FIELDS, delta
from zagor.state import Monitor, snapshot

HDD = {
    "device": {"protocol": "ATA"},
    "model_name": "Test HDD",
    "sata_version": {"string": "SATA 3.3"},
    "smart_status": {"passed": True},
    "temperature": {"current": 38},
    "power_on_time": {"hours": 1203},
    "power_cycle_count": 16,
    "ata_smart_attributes": {
        "table": [
            {"id": 5, "name": "Reallocated_Sector_Ct", "raw": {"value": 3}},
            {"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 2}},
        ]
    },
    "ata_smart_self_test_log": {
        "standard": {
            "table": [{"status": {"string": "Completed without error", "passed": True}}]
        }
    },
}
SSD = {
    "device": {"protocol": "ATA"},
    "smart_status": {"passed": True},
    "ata_smart_attributes": {
        "table": [
            {"id": 5, "name": "Vendor_Specific", "raw": {"value": 500}},
            {"id": 177, "name": "Wear_Leveling_Count", "raw": {"value": 99}},
        ]
    },
}
SAS = {
    "device": {"protocol": "SCSI"},
    "vendor": "Example",
    "product": "Demo SAS",
    "smart_status": {"passed": True},
    "scsi_grown_defect_list": 12,
    "scsi_error_counter_log": {
        "read": {"total_errors_corrected": 15000, "total_uncorrected_errors": 2}
    },
    "scsi_self_test_0": {"result": {"string": "Completed"}},
}
NVME = {
    "device": {"protocol": "NVMe"},
    "smart_status": {"passed": True},
    "nvme_smart_health_information_log": {
        "temperature": 55,
        "critical_warning": 1,
        "available_spare": 5,
        "available_spare_threshold": 10,
        "percentage_used": 88,
        "media_errors": 7,
    },
}


class SmartTests(unittest.TestCase):
    def test_hdd(self):
        s = smart.parse(HDD, 0)
        self.assertEqual(
            (s["status"], s["reallocated_sectors"], s["pending_sectors"]),
            ("WARNING", 3, 2),
        )
        self.assertEqual(s["self_test"], "Completed without error")

    def test_ssd_vendor_specific(self):
        s = smart.parse(SSD, 0)
        self.assertIsNone(s["temperature_c"])
        self.assertIsNone(s["reallocated_sectors"])
        self.assertEqual(s["wear_leveling_count"], 99)

    def test_sas(self):
        s = smart.parse(SAS, 0)
        self.assertEqual(
            (s["read_total_errors_corrected"], s["grown_defects"], s["status"]),
            (15000, 12, "WARNING"),
        )

    def test_nvme(self):
        s = smart.parse(NVME, 0)
        self.assertEqual(
            (s["temperature_c"], s["percentage_used"], s["status"]),
            (55, 88, "CRITICAL"),
        )

    def test_exit_bits(self):
        for code, status in [
            (0, "PASSED"),
            (1, "UNAVAILABLE"),
            (2, "UNAVAILABLE"),
            (4, "UNKNOWN"),
            (12, "CRITICAL"),
            (10, "CRITICAL"),
            (16, "CRITICAL"),
            (64, "WARNING"),
            (128, "WARNING"),
        ]:
            self.assertEqual(smart.parse(SSD, code)["status"], status)
        self.assertEqual(smart.parse({}, 0)["status"], "UNKNOWN")
        self.assertEqual(
            smart.parse({"smart_status": {"passed": False}}, 0)["status"], "CRITICAL"
        )


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ini = self.root / "config.ini"
        self.ini.write_text("[monitor]\ninterval=0.2\nskip_sleeping=yes\n")
        self.args = ["--config", str(self.ini)]
        self.cfg = options(self.args)
        self.proc = self.root / "diskstats"
        self.disk = self.root / "sda"
        self.disk.mkdir()
        (self.disk / "size").write_text("204800")
        (self.disk / "wwid").write_text("test1")
        self.proc.write_text("8 0 sda 1 0 2048 2 1 0 0 0 0 50 80\n")
        for k, v in [("SYS", self.root), ("PROC", self.proc)]:
            p = patch.object(linux, k, v)
            p.start()
            self.addCleanup(p.stop)

    def test_config(self):
        self.assertEqual(options(self.args + ["--interval", "5"]).interval, 5)
        for line in [
            "warning=60",
            "timeout=nan",
            "ascii=wrong",
            "exclude=../sda",
            "bad=true",
            "smart_interval=0",
        ]:
            self.ini.write_text("[monitor]\n" + line)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                options(self.args)

    async def test_real_subprocess_with_synthetic_output(self):
        launch = asyncio.create_subprocess_exec

        async def fake(*args, **kwargs):
            return await launch(
                sys.executable,
                "-c",
                "import sys; print(sys.argv[1]); sys.exit(64)",
                json.dumps(SSD),
                **kwargs,
            )

        with patch("asyncio.create_subprocess_exec", side_effect=fake):
            result = await smart.query("sda", self.cfg)
            self.assertEqual((result["exit_code"], result["status"]), (64, "WARNING"))

    async def test_timeout(self):
        proc = Mock(
            returncode=None,
            communicate=AsyncMock(side_effect=[asyncio.TimeoutError(), (b"", None)]),
        )
        with patch("asyncio.create_subprocess_exec", return_value=proc) as launch:
            self.assertIn("timeout", (await smart.query("sda", self.cfg))["error"])
            proc.kill.assert_called_once()
            self.assertEqual(launch.call_args.args[-3:], ("-n", "standby", "/dev/sda"))

    async def test_permission_and_invalid(self):
        with patch("asyncio.create_subprocess_exec", side_effect=PermissionError()):
            self.assertEqual(
                (await smart.query("sda", self.cfg))["status"], "UNAVAILABLE"
            )
        with patch(
            "asyncio.create_subprocess_exec",
            return_value=Mock(
                returncode=0, communicate=AsyncMock(return_value=(b"{", None))
            ),
        ):
            self.assertIn("invalid", (await smart.query("sda", self.cfg))["error"])

    def test_identity_and_reset(self):
        devices = linux.discover(self.cfg)
        old, rows = linux.sample(devices, {}, 2)
        self.assertNotIn("util_pct", rows["sda"])
        _, rows = linux.sample(devices, old, 2)
        self.assertEqual(rows["sda"]["util_pct"], 0)
        self.assertIsNone(rows["sda"]["read_await_ms"])
        (self.disk / "wwid").write_text("test2")
        _, rows = linux.sample(linux.discover(self.cfg), old, 2)
        self.assertIsNone(rows["sda"]["sample_s"])
        (self.disk / "diskseq").write_text("3")
        self.assertEqual(linux.sample(devices, old, 2), ({}, {}))
        self.assertIsNone(delta((1, [2] * 11), (1, [0] * 11), 2))

    async def test_stale_and_removal(self):
        m = Monitor(self.cfg)
        with patch.object(
            smart,
            "query",
            side_effect=[smart.parse(SSD, 0), smart.unavailable("timeout")],
        ):
            for t in [1, 2, 48, 49]:
                m.tick(t)
                await asyncio.sleep(0)
            self.assertEqual(m.rows()[0]["smart"]["status"], "STALE")
            (self.disk / "size").unlink()
            m.tick(70)
            self.assertEqual(m.rows(), [])
        await m.close()

    async def test_bounded_polling(self):
        for name in ("sdb", "sdc", "sdd"):
            (self.root / name).mkdir()
            (self.root / name / "size").write_text("100")
        m = Monitor(self.cfg)
        with patch.object(smart, "query", side_effect=wait_until_cancelled):
            for t in range(1, 100):
                m.tick(t)
                await asyncio.sleep(0)
                self.assertEqual(len(m.tasks), 2)
            await m.close()
            self.assertTrue(all(t.cancelled() for t in m.tasks.values()))

    async def test_snapshot_and_views(self):
        m = Monitor(self.cfg)
        with patch.object(smart, "query", return_value=smart.parse(NVME, 0)):
            data = json.loads(json.dumps(await snapshot(m)))
        row = data["devices"][0]
        self.assertEqual(row["io"]["total_read_bytes"], 1048576)
        self.assertIsNone(row["io"]["read_await_ms"])
        self.assertEqual(row["temperature_status"], "CRITICAL")
        state = ui.State()
        for key, view in [
            ("F2", 0),
            ("enter", 4),
            ("esc", 0),
            ("F3", 1),
            ("right", 2),
            ("F5", 3),
            ("?", 5),
        ]:
            state.key(key, [row])
            self.assertEqual(state.view, view)
            for w, h in [(80, 24), (120, 35), (42, 10), (1, 1)]:
                lines, _ = ui.layout(m, state, w, h, 5, True)
                self.assertEqual(len(lines), h)
                self.assertTrue(all(len(s) < w for s, _, _ in lines))
        await m.close()

    async def test_single_pass_slow_snapshot(self):
        for name in ("sdb", "sdc"):
            (self.root / name).mkdir()
            (self.root / name / "size").write_text("100")
        self.cfg.smart_interval = 0.001

        async def slow(name, cfg):
            await asyncio.sleep(0.015)
            return smart.unavailable("no support")

        with patch.object(smart, "query", side_effect=slow) as poll:
            result = await asyncio.wait_for(snapshot(Monitor(self.cfg)), 2)
            self.assertEqual(poll.await_count, 3)
            self.assertIsNone(result["devices"][1]["smart"]["power_cycles"])

    async def test_input_loop(self):
        m = Monitor(self.cfg)
        c = Mock(
            KEY_UP=259,
            KEY_DOWN=258,
            KEY_LEFT=260,
            KEY_RIGHT=261,
            KEY_ENTER=343,
            KEY_NPAGE=338,
            KEY_PPAGE=339,
            KEY_F0=264,
            KEY_RESIZE=410,
            A_DIM=1,
            A_REVERSE=2,
            A_BOLD=4,
        )
        m.cfg.color = False
        screen = Mock(encoding="ascii")
        screen.getmaxyx.return_value = (24, 80)
        screen.getch.side_effect = [10, 27, 267, 268, 410, ord("p"), ord("?"), ord("q")]
        with patch.object(smart, "query", return_value=smart.parse(HDD, 0)):
            await ui.run(screen, m, c)
            await m.close()
        output = " ".join(call.args[2] for call in screen.addnstr.call_args_list)
        for label in (
            "ZAGOR",
            "Overview",
            "Device Information",
            "SMART Health",
            "I/O Performance",
            "PAUSED",
            "Help",
        ):
            self.assertIn(label, output)

    def test_sort_hide_and_selection(self):
        m = Monitor(self.cfg)
        m.devices = linux.discover(self.cfg)
        m.devices["sdb"] = m.devices["sda"]
        m.health = {"sda": smart.parse(HDD, 0), "sdb": smart.parse(NVME, 0)}
        m.io = {"sda": {"sample_s": 2, "util_pct": 0}}
        state = ui.State()
        rows = state.visible(m.rows())
        state.key("down", rows)
        state.key("s", rows)
        self.assertEqual(state.visible(rows)[0]["device"], "sdb")
        state.key("r", rows)
        self.assertEqual(state.visible(rows)[0]["device"], "sda")
        state.key("h", rows)
        self.assertEqual([r["device"] for r in state.visible(rows)], ["sdb"])

    def test_history(self):
        now = datetime.now().replace(hour=12, microsecond=0)
        path = self.root / (now.date().isoformat() + ".csv")
        with path.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS)
            for ago, dt, latency in [(60, 2, 10), (0, 6, 30)]:
                writer.writerow(
                    [
                        (now - timedelta(seconds=ago)).astimezone().isoformat(),
                        dt,
                        "sda",
                        "Example, HDD",
                        1,
                        0,
                        1,
                        0,
                        latency,
                        "",
                        1,
                        latency,
                        1048576 * dt,
                        0,
                    ]
                )
            f.write("bad,row\npartial")
        for period in range(4):
            d = summarize(self.root, "sda", period, now, Event())
            self.assertEqual(
                (d["read_avg"], d["read_ms"], d["util"], d["skipped"]), (1, 25, 25, 2)
            )
            self.assertIsNone(d["write_ms"])
            self.assertIn(None, d["graph"])
        self.assertEqual(summarize(self.root, "sdb", 0, now, Event())["samples"], 0)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux pseudo-terminal")
    def test_curses_exit(self):
        import pty
        import termios

        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        before = termios.tcgetattr(slave)
        script = """import runpy,sys
from pathlib import Path
sys.path.insert(0,sys.argv.pop(1))
from zagor import linux
linux.SYS=Path(sys.argv.pop(1))/'missing'
linux.PROC=linux.SYS/'diskstats'
runpy.run_path(str(Path(sys.path[0])/'zagor-monitor'),run_name='__main__')
"""
        with subprocess.Popen(
            [sys.executable, "-c", script, str(BIN), str(self.root), *self.args],
            stdin=slave,
            stdout=slave,
            stderr=subprocess.PIPE,
            env=dict(os.environ, TERM="xterm"),
        ) as proc:
            try:
                import select

                output = b""
                while b"ZAGOR" not in output:
                    self.assertTrue(select.select([master], [], [], 3)[0])
                    output += os.read(master, 4096)
                os.write(master, b"?q")
                _, err = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, err)
                self.assertEqual(before, termios.tcgetattr(slave))

            finally:
                proc.kill()


async def wait_until_cancelled(*args):
    await asyncio.Event().wait()
