from pathlib import Path

from .config import DEVICE
from .metrics import counters, delta

SYS = Path("/sys/block")
PROC = Path("/proc/diskstats")


def read(root, *keys):
    for key in keys:
        try:
            value = (root / key).read_text(errors="replace").strip()
            if value:
                return value
        except OSError:
            pass


def number(root, key):
    try:
        return int(read(root, key) or "")
    except ValueError:
        return None


def discover(cfg):
    result = {}
    for root in sorted(SYS.iterdir()):
        name = root.name
        if (
            not DEVICE.fullmatch(name)
            or name in cfg.exclude
            or (cfg.include and name not in cfg.include)
        ):
            continue
        size = number(root, "size")
        if not size:
            continue
        rot = number(root, "queue/rotational")
        info = dict(
            path="/dev/" + name,
            model=read(root, "device/model"),
            manufacturer=read(root, "device/vendor"),
            serial=read(root, "device/serial", "serial"),
            wwn=read(root, "wwid", "device/wwid"),
            firmware=read(root, "device/firmware_rev", "device/rev"),
            capacity_bytes=size * 512,
            transport=read(root, "device/transport"),
            rotational=bool(rot) if rot in (0, 1) else None,
            logical_sector_bytes=number(root, "queue/logical_block_size"),
            physical_sector_bytes=number(root, "queue/physical_block_size"),
            type="NVMe" if name.startswith("nvme") else {0: "SSD", 1: "HDD"}.get(rot),
        )
        if info["manufacturer"] in ("ATA", "SATA", "NVMe"):
            info["manufacturer"] = None
        if read(root, "device/sas_address"):
            info["transport"] = "SAS"
        try:
            generation = (read(root, "diskseq"), root.stat().st_ino)
        except OSError:
            continue
        identity = (
            generation,
            info["wwn"],
            info["serial"],
            info["model"],
            size,
            read(root, "dev"),
        )
        result[name] = (identity, info)
    return result


def sample(devices, previous, elapsed):
    current = {}
    for name, (dev, values) in counters(PROC.read_text().splitlines()):
        if name not in devices:
            continue
        ident = devices[name][0]
        root = SYS / name
        try:
            if (read(root, "diskseq"), root.stat().st_ino) != ident[0]:
                continue
        except OSError:
            continue
        current[name] = ((dev, ident), values)
    result = {}
    for name, (key, v) in current.items():
        rates = delta(previous.get(name), current[name], elapsed)
        result[name] = dict(
            total_read_bytes=v[2] * 512,
            total_write_bytes=v[6] * 512,
            sample_s=elapsed if rates else None,
            **(rates or {}),
        )
    return current, result
