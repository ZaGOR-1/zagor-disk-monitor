import csv
import importlib.machinery
import importlib.util
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "bin/disk-io-logger"
loader = importlib.machinery.SourceFileLoader("logger", str(path))
logger = importlib.util.module_from_spec(
    importlib.util.spec_from_loader(loader.name, loader)
)
loader.exec_module(logger)


class LoggerTests(unittest.TestCase):
    def test_metrics(self):
        old = {"sda": (("8", "0"), [0] * 11)}
        new = {"sda": (("8", "0"), [10, 0, 2048, 100, 5, 0, 4096, 100, 0, 500, 2000])}
        with patch.object(logger, "model", return_value="Test HDD"):
            (row,) = logger.rows(old, new, 2, "test", False)
        record = dict(zip(logger.FIELDS, row, strict=True))
        self.assertEqual(record["read_mib_s"], 0.5)
        self.assertEqual(record["write_mib_s"], 1.0)
        self.assertEqual(record["read_iops"], 5)
        self.assertEqual(record["write_iops"], 2.5)
        self.assertEqual(record["read_await_ms"], 10)
        self.assertEqual(record["write_await_ms"], 20)
        self.assertEqual(record["queue"], 1)
        self.assertEqual(record["util_pct"], 25)
        self.assertEqual(record["read_bytes"], 1048576)
        self.assertEqual(record["write_bytes"], 2097152)

    def test_model_round_trip_single_physical_line(self):
        from zagor import history

        now = datetime(2025, 1, 1, 12).astimezone()
        old = {"sda": (("8", "0"), [0] * 11)}
        new = {"sda": (("8", "0"), [10, 0, 2048, 100, 5, 0, 4096, 100, 0, 500, 2000])}
        cases = [
            ("Disk\nA", "Disk A"),
            ("Disk\rB", "Disk B"),
            ('Drive, "C" \u03a9', 'Drive, "C" \u03a9'),
            ("Disk\x1b[31m\tD\x07", "Disk [31m D "),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "2025-01-01.csv"
            with history.open_csv(path, "a") as stream:
                writer = csv.writer(stream)
                writer.writerow(logger.FIELDS)
                for raw, expected in cases:
                    with patch.object(Path, "read_text", return_value=raw):
                        (row,) = logger.rows(old, new, 2, now.isoformat(), False)
                    self.assertEqual(row[3], expected)
                    self.assertEqual(
                        row[4:], (0.5, 1, 5, 2.5, 10, 20, 1, 25, 1048576, 2097152)
                    )
                    writer.writerow(row)
            physical = path.read_bytes().splitlines()
            self.assertEqual(len(physical), 1 + len(cases))
            decoded = list(csv.reader(line.decode("utf8") for line in physical))
            self.assertEqual([r[3] for r in decoded[1:]], [model for _, model in cases])
            result = history.summarize(Path(tmp), "sda", 3, now, Event())
            self.assertEqual((result["samples"], result["skipped"]), (len(cases), 0))
            self.assertEqual(result["write_bytes"], len(cases) * 2097152)

    def test_legacy_idle_csv_contract(self):
        self.assertEqual(
            ",".join(logger.FIELDS),
            "timestamp,sample_s,device,model,read_mib_s,write_mib_s,"
            "read_iops,write_iops,read_await_ms,write_await_ms,queue,"
            "util_pct,read_bytes,write_bytes",
        )
        idle = {"sda": (("8", "0"), [0] * 11)}
        with patch.object(logger, "model", return_value="Test HDD"):
            (row,) = logger.rows(idle, idle, 2.0, "test", False)
        self.assertEqual(
            row, ("test", 2.0, "sda", "Test HDD", 0, 0, 0, 0, "", "", 0, 0, 0, 0)
        )

    @patch.object(logger, "model", return_value="Fixture")
    def test_idle_and_reset(self, _model):
        idle = {"sda": (("8", "0"), [0] * 11)}
        self.assertEqual(list(logger.rows(idle, idle, 2, "test", True)), [])
        self.assertEqual(len(list(logger.rows(idle, idle, 2, "test", False))), 1)
        old = {"sda": (("8", "0"), [1] * 11)}
        self.assertEqual(list(logger.rows(old, idle, 2, "test", False)), [])


if __name__ == "__main__":
    unittest.main()
