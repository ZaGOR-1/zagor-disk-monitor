import asyncio
import json
import math

from .config import DEVICE

ATA = {
    "Reallocated_Sector_Ct": "reallocated_sectors",
    "Current_Pending_Sector": "pending_sectors",
    "Offline_Uncorrectable": "offline_uncorrectable",
    "Reported_Uncorrect": "reported_uncorrectable",
    "UDMA_CRC_Error_Count": "crc_errors",
    "Wear_Leveling_Count": "wear_leveling_count",
    "Media_Wearout_Indicator": "media_wearout_indicator",
    "Percent_Lifetime_Remain": "lifetime_remaining_pct",
}


SAS_COUNTERS = tuple(
    f"{op}_{field}"
    for op in ("read", "write", "verify")
    for field in ("total_errors_corrected", "total_uncorrected_errors")
)
NVME = (
    "percentage_used",
    "available_spare",
    "available_spare_threshold",
    "media_errors",
    "critical_warning",
)
FIELDS = (
    "protocol",
    "temperature_c",
    "passed",
    "exit_code",
    "power_on_hours",
    "power_cycles",
    "self_test",
    *ATA.values(),
    *NVME,
    "grown_defects",
    *SAS_COUNTERS,
)


def unavailable(reason, code=None):
    return dict(
        dict.fromkeys(FIELDS), status="UNAVAILABLE", error=reason, exit_code=code
    )


def num(v):
    return v if type(v) in (int, float) and math.isfinite(v) else None


def parse(d, code):
    if code < 0 or (code & 3 and not code & 24):
        return unavailable(
            f"smartctl {code}: check access, standby or device support", code
        )
    nv = d.get("nvme_smart_health_information_log", {})
    passed = d.get("smart_status", {}).get("passed")
    temp = num(d.get("temperature", {}).get("current"))
    protocol = d.get("device", {}).get("protocol")
    if protocol is not None and not isinstance(protocol, str):
        raise ValueError
    if (
        d.get("smart_support", {}).get("available") is False
        and passed is None
        and not code & 24
    ):
        return unavailable("SMART unsupported", code)
    s = dict(
        dict.fromkeys(FIELDS),
        protocol=protocol,
        temperature_c=temp if temp is not None else num(nv.get("temperature")),
        passed=passed if type(passed) is bool else None,
        exit_code=code,
        power_on_hours=num(
            d.get("power_on_time", {}).get("hours", nv.get("power_on_hours"))
        ),
        power_cycles=num(d.get("power_cycle_count", nv.get("power_cycles"))),
        self_test=None,
        error="partial SMART command failure" if code & 4 else None,
    )
    test = {}
    if nv or protocol == "NVMe":
        for k in NVME:
            s[k] = num(nv.get(k))
        table = d.get("nvme_self_test_log", {}).get("table")
        if table:
            test = table[0].get("self_test_result", {})
    elif protocol == "SCSI" or "scsi_error_counter_log" in d:
        s["grown_defects"] = num(d.get("scsi_grown_defect_list"))
        for direction in ("read", "write", "verify"):
            row = d.get("scsi_error_counter_log", {}).get(direction, {})
            for key in ("total_errors_corrected", "total_uncorrected_errors"):
                s[direction + "_" + key] = num(row.get(key))
        test = (d.get("scsi_self_test_0") or d.get("scsi_self_test_1") or {}).get(
            "result", {}
        )
    else:
        for attr in d.get("ata_smart_attributes", {}).get("table", []):
            key = ATA.get(attr.get("name"))
            if key:
                value = (
                    attr.get("value")
                    if key in ("media_wearout_indicator", "lifetime_remaining_pct")
                    else attr.get("raw", {}).get("value")
                )
                s[key] = num(value)
        log = d.get("ata_smart_self_test_log", {})
        table = log.get("extended", {}).get("table") or log.get("standard", {}).get(
            "table"
        )
        test = (
            table[0].get("status", {})
            if table
            else d.get("ata_smart_data", {}).get("self_test", {}).get("status", {})
        )
    s["self_test"] = test.get("string")
    if not isinstance(s["self_test"], str):
        s["self_test"] = None
    if s["passed"] is False or code & 24 or s["critical_warning"]:
        status = "CRITICAL"
    elif (
        code & 224
        or test.get("passed") is False
        or any(
            s.get(k)
            for k in (
                "pending_sectors",
                "offline_uncorrectable",
                "reported_uncorrectable",
                "media_errors",
                "read_total_uncorrected_errors",
                "write_total_uncorrected_errors",
                "verify_total_uncorrected_errors",
            )
        )
        or (s["percentage_used"] or 0) >= 100
        or (
            s["available_spare"] is not None
            and s["available_spare"] < (s["available_spare_threshold"] or 0)
        )
    ):
        status = "WARNING"
    elif code & 4 or s["passed"] is None:
        status = "UNKNOWN"
    else:
        status = "PASSED"
    s["status"] = status
    wwn = d.get("wwn", {})
    transport = (
        "SATA"
        if "sata_version" in d
        else "SAS"
        if "sas_protocol_port" in d
        else protocol
    )
    info = dict(
        model=d.get("model_name") or d.get("product"),
        manufacturer=d.get("vendor"),
        serial=d.get("serial_number"),
        firmware=d.get("firmware_version") or d.get("revision"),
        transport=transport,
        wwn=".".join(str(wwn[k]) for k in ("naa", "oui", "id"))
        if all(k in wwn for k in ("naa", "oui", "id"))
        else None,
    )
    s["info"] = {k: v for k, v in info.items() if isinstance(v, str) and v}
    return s


async def query(name, cfg):
    if not DEVICE.fullmatch(name):
        return unavailable("invalid device")
    args = ["smartctl", "-a", "-j"]
    if cfg.skip_sleeping:
        args.extend(["-n", "standby"])
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            "/dev/" + name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), cfg.timeout)
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()
        if proc.returncode < 0 or (proc.returncode & 3 and not proc.returncode & 24):
            return parse({}, proc.returncode)
        try:
            return parse(json.loads(out), proc.returncode)
        except ValueError:
            if proc.returncode & 24:
                result = parse({}, proc.returncode)
                result["error"] = "invalid smartctl JSON"
                return result
            raise
    except asyncio.TimeoutError:
        return unavailable("SMART timeout")
    except OSError as e:
        return unavailable(e.strerror or "cannot run smartctl")
    except (
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        return unavailable("invalid smartctl JSON")
