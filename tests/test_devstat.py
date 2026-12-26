"""Sanitized smartctl-shaped fixtures. No block device or real smartctl needed."""

import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
from zagor import linux, smart, ui
from zagor.state import DEVSTAT_INTERVAL, Monitor, snapshot


def fixture(name="ata-hyperx"):
    path = Path(__file__).parent / "fixtures" / (name + ".json")
    return json.loads(path.read_text(encoding="utf8"))


def statistics(doc):
    return smart.parse(doc, 0)["ata_device_statistics"]


def pages(doc):
    return doc["ata_device_statistics"]["pages"]


class ParsingTests(unittest.TestCase):
    def test_hyperx_and_vendor_provenance(self):
        doc = fixture()
        health = smart.parse(doc, 0)
        stats = health["ata_device_statistics"]
        self.assertEqual(
            (stats["endurance_used_pct"], stats["endurance_remaining_pct"]), (31, 69)
        )
        self.assertEqual(stats["lifetime_host_bytes_written"], 1592274590208)
        self.assertEqual(stats["lifetime_host_bytes_read"], 1919947092480)
        self.assertEqual(
            (stats["read_commands"], stats["write_commands"]), (42334, 43337)
        )
        self.assertEqual(
            (stats["power_on_hours"], stats["lifetime_power_on_resets"]), (10513, 2249)
        )
        self.assertEqual(health["media_wearout_indicator"], 100)
        self.assertEqual(health["ata_vendor_attributes"]["231"]["normalized"], 84)
        self.assertIsNone(health["lifetime_remaining_pct"])
        self.assertIsNone(health["percentage_used"])
        self.assertEqual(health["status"], "PASSED")

    def test_legacy_json_keys_unchanged(self):
        doc = fixture()
        doc["temperature"] = {"current": 19}
        after = smart.parse(doc, 0)
        del doc["ata_device_statistics"]
        before = smart.parse(doc, 0)
        for key in before.keys() - {"ata_device_statistics"}:
            self.assertEqual(before[key], after[key], key)
        self.assertEqual(after["temperature_c"], 19)
        self.assertIsNone(before["ata_device_statistics"])

    def test_no_vendor_unit_guesses(self):
        doc = fixture()
        del doc["ata_device_statistics"]
        doc["ata_smart_attributes"]["table"].extend(
            dict(id=i, name="Unknown_Attribute", raw={"value": 1234})
            for i in (241, 242)
        )
        s = smart.parse(doc, 0)
        self.assertIsNone(s["ata_device_statistics"])
        self.assertEqual(s["ata_vendor_attributes"]["242"]["raw"], 1234)
        self.assertIsNone(s["lifetime_remaining_pct"])

    def test_512e_rotating_disk(self):
        doc = fixture("ata-hdd")
        stats = statistics(doc)
        self.assertEqual(stats["lifetime_host_bytes_written"], 131072 * 512)
        self.assertEqual(stats["lifetime_host_bytes_read"], 524288 * 512)
        self.assertIsNone(stats["endurance_used_pct"])
        self.assertIsNone(stats["endurance_remaining_pct"])

    def test_4kn_large_exact_counters(self):
        doc = fixture("ata-hdd")
        doc["logical_block_size"] = 4096
        for row in pages(doc)[0]["table"]:
            row["value"] = 2**48 - 1
        s = statistics(doc)
        self.assertIs(type(s["lifetime_host_bytes_read"]), int)
        self.assertEqual(s["lifetime_host_bytes_read"], (2**48 - 1) * 4096)
        self.assertEqual(s["write_commands"], 2**48 - 1)

    def test_invalid_sector_sizes_preserve_counts(self):
        doc = fixture()
        del doc["logical_block_size"]
        self.assertIsNone(statistics(doc)["lifetime_host_bytes_read"])
        for size in (None, True, -512, 0, 1, 513, 520, 4096.0, "512", 2**63):
            doc["logical_block_size"] = size
            s = statistics(doc)
            self.assertIsNone(s["lifetime_host_bytes_written"], size)
            self.assertIsNone(s["logical_sector_bytes"])
            self.assertEqual(s["logical_sectors_read"], 3749896665)

    def test_endurance_boundaries(self):
        doc = fixture()
        pages(doc).pop(0)
        row = pages(doc)[0]["table"][0]
        for value in (0, 31, 100, 101, 254, 255):
            row["value"] = value
            h = smart.parse(doc, 0)
            s = h["ata_device_statistics"]
            self.assertEqual(s["endurance_used_pct"], value)
            self.assertEqual(s["endurance_remaining_pct"], max(0, 100 - value))
            self.assertEqual(s["endurance_saturated"], value == 255)
            self.assertIsNone(s["lifetime_host_bytes_written"])
            self.assertEqual(h["status"], "PASSED")
        self.assertIn(">=255%", " ".join(text for text, _ in ui.ata_details(h)))

    def test_invalid_endurance(self):
        for value in (None, False, -1, 256, 31.0, "31", [], {}):
            doc = fixture()
            pages(doc)[1]["table"][0]["value"] = value
            s = statistics(doc)
            self.assertIsNone(s["endurance_used_pct"])
            self.assertIsNone(s["endurance_remaining_pct"])
            self.assertIsNotNone(s["logical_sectors_read"])

    def test_flags_offsets_and_sizes(self):
        for change in (
            {"flags": None},
            {"flags": {}},
            {"flags": {"valid": True}},
            {"flags": {"valid": False, "value": 192}},
            {"flags": {"valid": 1, "value": 192}},
            {"flags": {"valid": True, "value": 64}},
            {"flags": {"valid": True, "value": 128}},
            {"flags": {"valid": True, "value": 192, "supported": False}},
            {"flags": {"valid": True, "value": 224, "normalized": True}},
            {"flags": {"valid": True, "value": 192, "normalized": True}},
            {"size": 1},
            {"offset": 24.0},
            {"offset": "0x18"},
            {"value": 2**48},
        ):
            doc = fixture()
            pages(doc)[0]["table"][2].update(change)
            stats = statistics(doc)
            self.assertIsNone(stats["logical_sectors_written"], change)
            self.assertEqual(stats["read_commands"], 42334)

    def test_zero_and_command_width_variant(self):
        doc = fixture()
        for row in pages(doc)[0]["table"]:
            row["value"] = 0
            row["name"] = "ignored"
            if row["offset"] in (32, 48):
                row["size"] = 4
        pages(doc).reverse()
        s = statistics(doc)
        for key in (
            "lifetime_host_bytes_read",
            "lifetime_host_bytes_written",
            "read_commands",
            "write_commands",
        ):
            self.assertEqual(s[key], 0)
        self.assertEqual(ui.host_volume(0), "0 B")
        self.assertEqual(ui.host_volume(None), "N/A")

    def test_incomplete_log(self):
        for log in (
            None,
            {},
            [],
            {"pages": {}},
            {
                "pages": [
                    None,
                    {"number": []},
                    {"number": 1, "table": [None, {}, {"offset": []}]},
                ]
            },
        ):
            stats = statistics(dict(fixture(), ata_device_statistics=log))
            self.assertIsNone(stats["source"])
            self.assertEqual(stats["freshness"], "UNAVAILABLE")

    def test_native_protocols_ignore_ata(self):
        for protocol in ("NVMe", "SCSI", "SAS"):
            doc = fixture()
            doc["device"]["protocol"] = protocol
            if protocol == "NVMe":
                doc["nvme_smart_health_information_log"] = {"percentage_used": 22}
                self.assertEqual(smart.parse(doc, 0)["percentage_used"], 22)
            self.assertIsNone(statistics(doc))


class PollTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(
            interval=0.2,
            smart_interval=45,
            discovery_interval=15,
            timeout=5,
            skip_sleeping=True,
            warning=45,
            critical=55,
        )
        self.device = (
            1,
            {
                "model": "Test",
                "serial": None,
                "transport": "sas",
                "logical_sector_bytes": 512,
            },
        )
        self.m = Monitor(self.cfg)
        self.addAsyncCleanup(self.m.close)
        for method, value in (
            ("discover", {"sda": self.device}),
            ("inspect_device", self.device),
            ("sample", ({}, {"sda": {"total_read_bytes": 1024}})),
        ):
            mock = patch.object(linux, method, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        self.health = fixture()
        self.log = self.health.pop("ata_device_statistics")
        self.extra = {
            k: self.health[k] for k in ("device", "model_name", "logical_block_size")
        }
        self.extra["ata_device_statistics"] = self.log
        self.runner = patch.object(smart, "_run")
        self.run_command = self.runner.start()
        self.addCleanup(self.runner.stop)

    async def poll(self, t=1):
        self.m.tick(t)
        await self.m.tasks["sda"]
        self.m.tick(t + 0.1, poll=False)
        return self.m.rows()[0]["smart"]

    async def test_snapshot_contract_and_view(self):
        self.run_command.side_effect = [(0, self.health), (0, self.extra)]
        result = json.loads(json.dumps(await snapshot(self.m), allow_nan=False))
        row = result["devices"][0]
        self.assertEqual(row["io"]["total_read_bytes"], 1024)
        stats = row["smart"]["ata_device_statistics"]
        self.assertEqual(stats["lifetime_host_bytes_read"], 1919947092480)
        self.assertIsNotNone(stats["collected_at"])
        self.assertEqual(stats["freshness"], "FRESH")
        text = "\n".join(line for line, _ in ui.details(row, 1, None, 0, True))
        for value in (
            "31%",
            "69%",
            "1.920 TB",
            "1.592 TB",
            "ATA Device Statistics",
            "Endurance Used",
        ):
            self.assertIn(value, text)
        self.assertNotIn("ata_device_statistics", text)
        self.assertEqual(result["errors"], [])

    async def test_sat_guard_and_cache(self):
        self.health["device"]["protocol"] = "ATA+SCSI"
        self.run_command.side_effect = [
            (0, self.health),
            (0, self.extra),
            (0, self.health),
            (0, self.health),
            (0, self.extra),
        ]
        stats = (await self.poll())["ata_device_statistics"]
        first, extra = self.run_command.await_args_list
        self.assertEqual(first.args[1], ["smartctl", "-a", "-j", "-n", "standby"])
        self.assertEqual(
            extra.args[1],
            ["smartctl", "-j", "-i", "-d", "sat", "-n", "standby,2,2", "-l", "devstat"],
        )
        self.assertLessEqual(extra.args[2], self.cfg.timeout)
        cached = (await self.poll(60))["ata_device_statistics"]
        self.assertEqual(cached["freshness"], "CACHED")
        self.assertEqual(cached["collected_at"], stats["collected_at"])
        self.assertEqual(self.run_command.await_count, 3)
        await self.poll(DEVSTAT_INTERVAL + 2)
        self.assertEqual(self.run_command.await_count, 5)

    async def test_no_additional_probe(self):
        for protocol, code, version in (
            ("ATA", 2, 5),
            ("SCSI", 0, 5),
            ("NVMe", 0, 5),
            ("ATA", 4, 5),
            ("ATA", 0, 2),
            (None, 0, 5),
        ):
            with self.subTest(protocol=protocol, code=code):
                doc = dict(
                    self.health,
                    device={"protocol": protocol},
                    smartctl={"version": [7, version]},
                )
                self.run_command.return_value = (code, doc)
                self.run_command.reset_mock()
                self.m = Monitor(self.cfg)
                s = await self.poll()
                self.run_command.assert_awaited_once()
                if code == 2:
                    self.assertEqual(s["status"], "UNAVAILABLE")
                if code == 4:
                    self.assertEqual(s["status"], "UNKNOWN")
                    self.assertIsNotNone(s["error"])
                await self.m.close()

    async def test_integrated_statistics_avoid_extra_command(self):
        self.run_command.return_value = (0, fixture())
        s = await self.poll()
        self.run_command.assert_awaited_once()
        self.assertEqual(s["ata_device_statistics"]["endurance_used_pct"], 31)

    async def test_optional_errors_isolated(self):
        self.cfg.skip_sleeping = False
        for reply in (
            (0, {"device": {"protocol": "ATA"}}),
            (2, None),
            (4, None),
            (0, None),
            asyncio.TimeoutError(),
            PermissionError(),
        ):
            with self.subTest(reply=reply):
                self.m = Monitor(self.cfg)
                self.run_command.side_effect = [(0, self.health), reply]
                s = await self.poll()
                self.assertEqual(s["status"], "PASSED")
                self.assertIsNone(s["error"])
                self.assertFalse(self.m.errors)
                self.assertEqual(s["ata_device_statistics"]["freshness"], "UNAVAILABLE")
                self.assertIn("standby,2,2", self.run_command.await_args.args[1])
                await self.m.close()

    async def test_preserve_warning_critical_and_stale(self):
        self.run_command.side_effect = [
            (64, self.health),
            (4, None),
            (8, dict(self.health, smart_status={"passed": False})),
            (2, None),
        ]
        self.assertEqual((await self.poll())["status"], "WARNING")
        self.assertEqual((await self.poll(60))["status"], "CRITICAL")
        self.assertEqual((await self.poll(120))["status"], "CRITICAL")

    async def test_primary_failure_marks_cached_stats_stale(self):
        self.run_command.side_effect = [(0, self.health), (0, self.extra), (2, None)]
        original = (await self.poll())["ata_device_statistics"]
        stale = (await self.poll(60))["ata_device_statistics"]
        self.assertEqual(stale["freshness"], "STALE")
        self.assertEqual(stale["collected_at"], original["collected_at"])

    async def test_identity_mismatch(self):
        self.health["serial_number"] = "TEST-A"
        self.extra["serial_number"] = "TEST-B"
        self.run_command.side_effect = [(0, self.health), (0, self.extra)]
        s = await self.poll()
        self.assertIsNone(s["ata_device_statistics"]["logical_sectors_read"])
        self.assertEqual(s["status"], "PASSED")

    async def test_optional_critical_bits(self):
        self.run_command.side_effect = [(0, self.health), (8, None)]
        s = await self.poll()
        self.assertEqual(s["exit_code"], 0)
        self.assertEqual(s["status"], "CRITICAL")
        self.assertEqual(s["ata_device_statistics"]["exit_code"], 8)

    async def test_replacement_drops_cached_statistics(self):
        first = dict(self.health, serial_number="OLD")
        second = dict(self.health, serial_number="NEW")
        self.run_command.side_effect = [
            (0, first),
            (0, dict(self.extra, serial_number="OLD")),
            (0, second),
            (4, None),
            (0, second),
        ]
        self.assertEqual(
            (await self.poll())["ata_device_statistics"]["endurance_used_pct"], 31
        )
        for t in (60, 120):
            stats = (await self.poll(t))["ata_device_statistics"]
            self.assertIsNone(stats["endurance_used_pct"])
            self.assertEqual(stats["exit_code"], 4)
        self.assertEqual(self.run_command.await_count, 5)

    async def test_swap_before_optional_read(self):
        self.run_command.return_value = (0, self.health)
        with patch.object(linux, "inspect_device", return_value=None):
            self.m.tick(1)
            await self.m.tasks["sda"]
            self.m.tick(1.1, poll=False)
        self.run_command.assert_awaited_once()
        self.assertFalse(self.m.rows())

    async def test_shutdown_drains_optional_child(self):
        self.runner.stop()
        entered = asyncio.Event()

        async def communicate():
            if not entered.is_set():
                entered.set()
                await asyncio.Event().wait()
            return b"", None

        primary = Mock(
            returncode=0,
            communicate=AsyncMock(
                return_value=(json.dumps(self.health).encode(), None)
            ),
        )
        child = Mock(returncode=None, communicate=AsyncMock(side_effect=communicate))
        with patch.object(
            asyncio, "create_subprocess_exec", side_effect=[primary, child]
        ) as spawn:
            self.m.tick(1)
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.wait_for(self.m.close(), 2)
        self.assertEqual(spawn.await_count, 2)
        child.kill.assert_called_once()
        self.assertEqual(child.communicate.await_count, 2)
        self.assertTrue(self.m.tasks["sda"].cancelled())

    async def test_native_hyperx_devstat_75(self):
        native = fixture("ata-hyperx-devstat-75")
        for key in ("serial_number", "wwn"):
            self.health[key] = native[key]
        self.run_command.side_effect = [
            (0, self.health),
            (native["smartctl"]["exit_status"], native),
        ]
        health = await self.poll()
        self.assertEqual(health["smartctl_device_type"], "sat")
        self.assertEqual(health["status"], "PASSED")
        stats = health["ata_device_statistics"]
        for key, expected in {
            "lifetime_power_on_resets": 2249,
            "power_on_hours": 10514,
            "logical_sectors_written": 3110067454,
            "write_commands": 50390,
            "logical_sectors_read": 3750890787,
            "read_commands": 57122,
            "logical_sector_bytes": 512,
            "lifetime_host_bytes_read": 1920456082944,
            "lifetime_host_bytes_written": 1592354536448,
            "endurance_used_pct": 31,
            "endurance_remaining_pct": 69,
        }.items():
            self.assertEqual(stats[key], expected, key)

    async def test_reuse_explicit_type_without_guessing(self):
        self.cfg.skip_sleeping = False
        for i, kind in enumerate(("ata", "sat", "sat,12", "sat,16")):
            with self.subTest(kind=kind):
                self.health["device"]["type"] = kind
                self.run_command.side_effect = [(0, self.health), (0, self.extra)]
                health = await self.poll(1 + i * 60)
                self.assertEqual(health["smartctl_device_type"], kind)
                main, optional = self.run_command.await_args_list[-2:]
                self.assertEqual(main.args[1], ["smartctl", "-a", "-j"])
                self.assertEqual(
                    optional.args[1],
                    [
                        "smartctl",
                        "-j",
                        "-i",
                        "-d",
                        kind,
                        "-n",
                        "standby,2,2",
                        "-l",
                        "devstat",
                    ],
                )

    async def test_missing_invalid_and_bridge_types_skip_probe(self):
        self.run_command.side_effect = [(0, self.health), (0, self.extra)]
        await self.poll()
        self.run_command.side_effect = None
        self.run_command.return_value = (0, self.health)
        for i, kind in enumerate(
            (
                None,
                "",
                [],
                {},
                1,
                "auto",
                "ata ",
                "sat,auto",
                "sat,32",
                "sat+megaraid,1",
                "usbjmicron",
                "usbsunplus",
                "scsi",
                "sat\n",
            )
        ):
            with self.subTest(kind=kind):
                if kind is None:
                    self.health["device"].pop("type")
                else:
                    self.health["device"]["type"] = kind
                self.run_command.reset_mock()
                health = await self.poll(60 + i * 60)
                self.run_command.assert_awaited_once()
                self.assertEqual(health["status"], "PASSED")
                self.assertIsNone(health["error"])
                stats = health["ata_device_statistics"]
                self.assertEqual(stats["freshness"], "UNAVAILABLE")
                self.assertIn("device type", stats["error"])
                self.assertIsNone(stats["exit_code"])
                self.assertIsNone(stats["endurance_used_pct"])

    async def test_optional_standby_has_no_retry_or_fallback(self):
        standby = {
            "device": {"type": "sat", "protocol": "ATA"},
            "power_mode": "STANDBY",
        }
        self.run_command.side_effect = [
            (0, self.health),
            (2, standby),
            (0, self.health),
        ]
        for t in (1, 60):
            health = await self.poll(t)
            self.assertEqual(health["status"], "PASSED")
            stats = health["ata_device_statistics"]
            self.assertEqual(stats["exit_code"], 2)
            self.assertEqual(stats["freshness"], "UNAVAILABLE")
            self.assertIn("standby", stats["error"])
        self.assertEqual(self.run_command.await_count, 3)

    async def test_cached_optional_failure_survives_until_refresh(self):
        for code, doc in ((8, self.extra), (16, None), (12, self.extra)):
            with self.subTest(code=code):
                self.run_command.reset_mock()
                self.m = Monitor(self.cfg)
                self.run_command.side_effect = [
                    (0, self.health),
                    (code, doc),
                    (0, self.health),
                    (0, self.health),
                    (0, self.extra),
                ]
                first = await self.poll()
                cached = await self.poll(60)
                for health in (first, cached):
                    self.assertEqual(health["status"], "CRITICAL")
                    self.assertIs(health["passed"], True)
                    self.assertEqual(health["exit_code"], 0)
                    stats = health["ata_device_statistics"]
                    self.assertEqual(stats["exit_code"], code)
                    self.assertIs(stats["health_failure"], True)
                    self.assertIsNotNone(stats["collected_at"])
                self.assertIn("cached", cached["advisories"][-1])
                self.assertEqual(self.run_command.await_count, 3)
                fresh = await self.poll(DEVSTAT_INTERVAL + 2)
                self.assertEqual(fresh["status"], "PASSED")
                self.assertFalse(fresh["advisories"])
                await self.m.close()

    async def test_rejected_evidence_cannot_poison_cache(self):
        for code, doc in (
            (8, dict(self.extra, model_name="Other")),
            (-9, None),
            (16, {"device": {"protocol": "SCSI"}}),
        ):
            with self.subTest(code=code):
                self.run_command.reset_mock()
                self.m = Monitor(self.cfg)
                self.run_command.side_effect = [
                    (0, self.health),
                    (code, doc),
                    (0, self.health),
                ]
                for t in (1, 60):
                    health = await self.poll(t)
                    self.assertEqual(health["status"], "PASSED")
                    self.assertFalse(health["advisories"])
                await self.m.close()
