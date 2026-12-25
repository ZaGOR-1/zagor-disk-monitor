import csv
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import TextIO

from .metrics import FIELDS

PERIODS = ("Today", "24 hours", "7 days", "Retained")


# The logger emits one physical line per sample. Allow much more than
# a normal record but bound allocations before handing data to csv.reader.
DEVICE_INDEX = FIELDS.index("device")
MAX_LINE = 128 * 1024
INVALID_UTF8 = re.compile(r"[\udc80-\udcff]")


def _regular_file(path: str, flags: int) -> int:
    # The configured parent is trusted. Do not follow the final component.
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags, 0o666)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Expected a regular CSV file")
        return fd
    except OSError:
        os.close(fd)
        raise


def open_csv(path: Path, mode: str) -> TextIO:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        if mode != "a":
            raise
    else:
        if not stat.S_ISREG(entry.st_mode):
            raise OSError(f"Expected a regular CSV file: {path}")
    # Preserve undecodable bytes until the bounded reader can isolate their line.
    errors = "surrogateescape" if mode == "r" else "strict"
    return open(
        path, mode, encoding="utf8", errors=errors, newline="", opener=_regular_file
    )


def records(stream, stop):
    while not stop.is_set():
        line = stream.readline(MAX_LINE + 1)
        if not line:
            return
        if len(line) > MAX_LINE:
            while line and not line.endswith(("\n", "\r")) and not stop.is_set():
                line = stream.readline(MAX_LINE + 1)
            yield ""
        else:
            yield line


def summarize(directory, name, period, now, stop):
    if stop.is_set():
        return {"error": "History collection cancelled"}
    end = now.timestamp()
    start = (
        now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp(),
        end - 86400,
        end - 604800,
        0,
    )[period]
    totals = dict(samples=0, seconds=0, active_s=0, util=0, skipped=0)
    weights = {}
    for op in ("read", "write"):
        totals[op + "_bytes"] = totals[op + "_peak"] = 0
        weights[op] = [0, 0]
    # Keep only the most recent 32 samples. Gaps occupy an explicit slot.
    graph = []
    last = None
    try:
        paths = sorted(directory.iterdir())
    except OSError as e:
        return {"error": f"History unavailable: {e.strerror or type(e).__name__}"}
    for path in paths:
        if stop.is_set():
            return {"error": "History collection cancelled"}
        if not path.match("????-??-??.csv"):
            continue
        try:
            date = datetime.strptime(path.stem, "%Y-%m-%d").date()
            if date < datetime.fromtimestamp(start).date():
                continue
            with open_csv(path, "r") as f:
                lines = records(f, stop)
                if next(csv.reader([next(lines, "")]), []) != list(FIELDS):
                    totals["skipped"] += 1
                    continue
                for line in lines:
                    if stop.is_set():
                        return {"error": "History collection cancelled"}
                    try:
                        if not line.endswith("\n") or (
                            not line.isascii() and INVALID_UTF8.search(line)
                        ):
                            raise ValueError
                        fields = next(csv.reader([line], strict=True))
                        if len(fields) != len(FIELDS):
                            raise ValueError
                        if fields[DEVICE_INDEX] != name:
                            continue
                        row = dict(zip(FIELDS, fields, strict=True))
                        stamp = datetime.fromisoformat(row["timestamp"])
                        if stamp.tzinfo is None:
                            raise ValueError
                        t = stamp.timestamp()
                        if not start <= t <= end:
                            continue
                        values = {
                            k: float(row[k])
                            for k in FIELDS[4:]
                            if row[k] or not k.endswith("_await_ms")
                        }
                        dt = float(row["sample_s"])
                        if not 0.001 <= dt <= 1e9 or any(
                            not 0 <= v <= 1e30 for v in values.values()
                        ):
                            raise ValueError
                        counts = {op: int(row[op + "_bytes"]) for op in weights}
                    except (
                        ValueError,
                        OverflowError,
                        csv.Error,
                        StopIteration,
                        OSError,
                    ):
                        totals["skipped"] += 1
                        continue
                    totals["samples"] += 1
                    totals["seconds"] += dt
                    totals["util"] += values["util_pct"] * dt
                    if any(values.values()):
                        totals["active_s"] += dt
                    for op, (ops, delay) in weights.items():
                        totals[op + "_bytes"] += counts[op]
                        totals[op + "_peak"] = max(
                            totals[op + "_peak"], values[op + "_mib_s"]
                        )
                        ms = values.get(op + "_await_ms")
                        if ms is not None:
                            n = values[op + "_iops"] * dt
                            weights[op] = [ops + n, delay + n * ms]
                    if last is not None and t - last > dt + 1:
                        graph.append(None)
                    graph.append(sum(counts.values()) / dt / 1048576)
                    graph = graph[-32:]
                    last = t
        except (ValueError, OSError, csv.Error):
            totals["skipped"] += 1
    if stop.is_set():
        return {"error": "History collection cancelled"}
    if totals["seconds"]:
        totals["util"] /= totals["seconds"]
        for op, (ops, delay) in weights.items():
            totals[op + "_avg"] = totals[op + "_bytes"] / 1048576 / totals["seconds"]
            totals[op + "_ms"] = delay / ops if ops else None
    return dict(totals, graph=graph)
