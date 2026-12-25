"""Offline audit workload. Run from either checkout using this script's path."""

import csv
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from threading import Event
from types import SimpleNamespace

sys.path.insert(0, str(Path.cwd() / "bin"))
from zagor import VERSION, smart, ui
from zagor.history import summarize
from zagor.metrics import FIELDS, delta
from zagor.state import Monitor


def measure(call, repeats):
    call()
    times = []
    for _ in range(5):
        start = time.process_time_ns()
        for _ in range(repeats):
            call()
        times.append((time.process_time_ns() - start) / repeats / 1000)
    tracemalloc.start()
    call()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return round(median(times), 1), round(peak / 1024, 1)


def overview(count):
    monitor = Monitor(SimpleNamespace(interval=2, warning=45, critical=55))
    state = ui.State()
    for i in range(count):
        name = f"nvme{i}n1"
        monitor.devices[name] = (
            i,
            dict(type="NVMe", model="Fixture", capacity_bytes=10**12),
        )
        monitor.health[name] = smart.parse(
            {"temperature": {"current": 35}, "smart_status": {"passed": True}}, 0
        )
        metrics = delta(
            (i, [0] * 11), (i, [10, 0, 4096, 20, 5, 0, 2048, 5, 0, 100, 125]), 2
        )
        monitor.io[name] = dict(metrics, sample_s=2)
    return measure(lambda: ui.layout(monitor, state, 120, 24, 0, True), 500)


def history(directory):
    now = datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc)
    with (directory / "2026-01-01.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(FIELDS)
        for i in range(50000):
            stamp = now - timedelta(seconds=49999 - i)
            writer.writerow(
                [
                    stamp.isoformat(),
                    10,
                    f"sd{chr(97 + i % 10)}",
                    "Test",
                    1,
                    0,
                    1,
                    0,
                    12,
                    "",
                    1,
                    50,
                    10485760,
                    0,
                ]
            )

    def read():
        result = summarize(directory, "sda", 3, now, Event())
        assert result["samples"] == 5000 and result["read_avg"] == 1

    return measure(read, 1)


if __name__ == "__main__":
    print(VERSION, sys.version.split()[0], "CPU us, peak KiB")
    for count in (1, 5, 16, 32, 64):
        print(count, overview(count))
    with tempfile.TemporaryDirectory() as tmp:
        print("history", history(Path(tmp)))
