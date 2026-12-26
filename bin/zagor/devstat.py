"""ATA Device Statistics (GP/SMART log 04h). Never interpret vendor IDs as units."""

PROTOCOLS = ("ATA", "ATA+SCSI")
# ACS-3 A.5.4 and A.5.7. Keys are (page, byte offset), widths in bytes.
# Accept the reported four-byte command count variant as well as ACS's six.
ENTRIES = {
    (1, 0x08): ("lifetime_power_on_resets", (4,)),
    (1, 0x10): ("power_on_hours", (4,)),
    (1, 0x18): ("logical_sectors_written", (6,)),
    (1, 0x20): ("write_commands", (4, 6)),
    (1, 0x28): ("logical_sectors_read", (6,)),
    (1, 0x30): ("read_commands", (4, 6)),
    (7, 0x08): ("endurance_used_pct", (1,)),
}


def unavailable(error, code=None):
    return dict(
        dict.fromkeys(key for key, _ in ENTRIES.values()),
        logical_sector_bytes=None,
        lifetime_host_bytes_read=None,
        lifetime_host_bytes_written=None,
        endurance_remaining_pct=None,
        endurance_saturated=None,
        source=None,
        collected_at=None,
        freshness="UNAVAILABLE",
        error=error,
        exit_code=code,
    )


def valid_entry(entry, widths):
    flags = entry.get("flags")
    if not isinstance(flags, dict) or flags.get("valid") is not True:
        return False
    bits = flags.get("value")
    # smartctl omits unsupported entries. Reject inconsistent raw flag bytes.
    if type(bits) is not int or not 0xC0 <= bits <= 0xFF:
        return False
    if flags.get("supported", True) is not True:
        return False
    normalized = bool(bits & 0x20)
    if flags.get("normalized", normalized) is not normalized:
        return False
    # A normalized endurance percentage is meaningful, scaled counts aren't.
    if normalized and widths != (1,):
        return False
    size, value = entry.get("size"), entry.get("value")
    return (
        type(size) is int
        and size in widths
        and type(value) is int
        and 0 <= value < 1 << (8 * size)
    )


def parse(data, code=0):
    """Decode independent valid entries, keeping absent counters distinct from zero."""
    result = unavailable("no usable ATA Device Statistics", code)
    log = data.get("ata_device_statistics")
    pages = log.get("pages") if isinstance(log, dict) else None
    if not isinstance(pages, list):
        return result
    for page in pages:
        if not isinstance(page, dict) or type(page.get("number")) is not int:
            continue
        rows = page.get("table")
        if not isinstance(rows, list):
            continue
        for entry in rows:
            if not isinstance(entry, dict) or type(entry.get("offset")) is not int:
                continue
            spec = ENTRIES.get((page["number"], entry["offset"]))
            if spec and valid_entry(entry, spec[1]):
                result[spec[0]] = entry["value"]

    if all(result[key] is None for key, _ in ENTRIES.values()):
        return result
    result.update(source="ATA Device Statistics (0x04)", freshness="FRESH", error=None)
    # Use IDENTIFY from the same ATA device, never physical size or diskstats units.
    size = data.get("logical_block_size")
    if type(size) is int and 512 <= size <= 65536 and size & (size - 1) == 0:
        result["logical_sector_bytes"] = size
        for direction in ("read", "written"):
            count = result["logical_sectors_" + direction]
            if count is not None:
                result["lifetime_host_bytes_" + direction] = count * size
    used = result["endurance_used_pct"]
    if used is not None:
        result["endurance_remaining_pct"] = max(0, 100 - used)
        result["endurance_saturated"] = used == 255
    return result
