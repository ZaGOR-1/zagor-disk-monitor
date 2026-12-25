import importlib.machinery
import importlib.util
import unittest
from pathlib import Path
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
