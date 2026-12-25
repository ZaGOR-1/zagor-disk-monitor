import re

DEVICE = re.compile(r"(?:sd|hd|vd)[a-z]+|nvme[0-9]+n[0-9]+")

FIELDS = (
    "timestamp",
    "sample_s",
    "device",
    "model",
    "read_mib_s",
    "write_mib_s",
    "read_iops",
    "write_iops",
    "read_await_ms",
    "write_await_ms",
    "queue",
    "util_pct",
    "read_bytes",
    "write_bytes",
)


def counters(lines):
    for line in lines:
        p = line.split()
        if len(p) < 14 or not DEVICE.fullmatch(p[2]):
            continue
        try:
            values = list(map(int, p[3:14]))
        except ValueError:
            continue
        if all(0 <= v < 2**64 for v in values):
            yield p[2], (tuple(p[:2]), values)


def delta(old, new, elapsed):
    if old is None or old[0] != new[0] or elapsed <= 0:
        return None
    d = [b - a for a, b in zip(old[1], new[1], strict=True)]
    if any(v < 0 for i, v in enumerate(d) if i != 8):
        return None
    rb, wb = d[2] * 512, d[6] * 512
    return dict(
        read_mib_s=rb / 1048576 / elapsed,
        write_mib_s=wb / 1048576 / elapsed,
        read_iops=d[0] / elapsed,
        write_iops=d[4] / elapsed,
        read_await_ms=d[3] / d[0] if d[0] else None,
        write_await_ms=d[7] / d[4] if d[4] else None,
        queue=d[10] / (elapsed * 1000),
        util_pct=d[9] / (elapsed * 10),
        read_bytes=rb,
        write_bytes=wb,
    )
