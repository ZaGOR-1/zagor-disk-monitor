import csv
from datetime import datetime

from .metrics import FIELDS

PERIODS = ("Today", "24 hours", "7 days", "Retained")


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
            if path.is_symlink() or not path.is_file():
                continue
            date = datetime.strptime(path.stem, "%Y-%m-%d").date()
            if date < datetime.fromtimestamp(start).date():
                continue
            with path.open(encoding="utf8", newline="") as f:
                if next(csv.reader([f.readline()]), []) != list(FIELDS):
                    totals["skipped"] += 1
                    continue
                for line in f:
                    if stop.is_set():
                        return {"error": "History collection cancelled"}
                    try:
                        if not line.endswith("\n"):
                            raise ValueError
                        row = dict(
                            zip(
                                FIELDS,
                                next(csv.reader([line], strict=True)),
                                strict=True,
                            )
                        )
                        if row["device"] != name:
                            continue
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
    if totals["seconds"]:
        totals["util"] /= totals["seconds"]
        for op, (ops, delay) in weights.items():
            totals[op + "_avg"] = totals[op + "_bytes"] / 1048576 / totals["seconds"]
            totals[op + "_ms"] = delay / ops if ops else None
    return dict(totals, graph=graph)
