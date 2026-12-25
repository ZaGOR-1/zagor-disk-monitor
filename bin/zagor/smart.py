import asyncio
import json
import math

from .metrics import DEVICE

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
    "self_test_code",
    "start_stop_cycles",
    "pending_defects",
    "collected_at",
    *ATA.values(),
    *NVME,
    "grown_defects",
    *SAS_COUNTERS,
)


def unavailable(reason, code=None):
    return dict(
        dict.fromkeys(FIELDS),
        status="UNAVAILABLE",
        freshness="UNAVAILABLE",
        advisories=[],
        error=reason,
        exit_code=code,
    )


def num(v):
    return v if type(v) in (int, float) and math.isfinite(v) else None


def self_test_advisory(protocol, value, text, passed):
    # ATA stores the result in the high nibble and progress in the low one.
    if isinstance(value, int):
        if protocol == "SCSI":
            code = value
            failed = range(4, 8)
            if code == 3:
                return "self-test incomplete (error)"
        elif protocol == "NVMe":
            code = value
            failed = range(5, 8)
        else:
            code = value >> 4
            failed = range(3, 9)
        if code in failed:
            return "failed self-test"
        return None
    label = (text or "").lower()
    if any(word in label for word in ("aborted", "interrupted", "in progress")):
        return None
    if "incomplete" in label:
        return "self-test incomplete (error)"
    if passed is False or any(word in label for word in ("failed", "failure", "fatal")):
        return "failed self-test"
    return None


def assess(s, test_warning):
    # Keep the device's reported boolean untouched. Counts can be historical.
    reasons = s["advisories"]
    for key in (
        "reallocated_sectors",
        "pending_sectors",
        "offline_uncorrectable",
        "reported_uncorrectable",
        "crc_errors",
        "media_errors",
        "grown_defects",
        "pending_defects",
        "read_total_uncorrected_errors",
        "write_total_uncorrected_errors",
        "verify_total_uncorrected_errors",
    ):
        if (s[key] or 0) > 0:
            reasons.append(key.replace("_", " "))
    if test_warning:
        reasons.append(test_warning)
    if (s["percentage_used"] or 0) >= 100 or s["lifetime_remaining_pct"] == 0:
        reasons.append("rated lifetime consumed")
    if s["available_spare"] is not None and s["available_spare"] < (
        s["available_spare_threshold"] or 0
    ):
        reasons.append("low spare capacity")
    code = s["exit_code"]
    for bit, label in (
        (32, "past threshold crossing"),
        (64, "error log entries"),
        (128, "self-test log errors"),
    ):
        if code & bit:
            reasons.append(label)
    if s["passed"] is False or code & 24 or s["critical_warning"]:
        return "CRITICAL"
    if reasons:
        return "WARNING"
    if code & 4 or s["passed"] is None:
        return "UNKNOWN"
    return "PASSED"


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
        freshness="FRESH",
        advisories=[],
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
    test_protocol = "ATA"
    if nv or protocol == "NVMe":
        test_protocol = "NVMe"
        for k in NVME:
            s[k] = num(nv.get(k))
        table = d.get("nvme_self_test_log", {}).get("table")
        if table:
            test = table[0].get("self_test_result", {})
    elif protocol in ("SCSI", "SAS") or any(k.startswith("scsi_") for k in d):
        test_protocol = "SCSI"
        pending = d.get("scsi_pending_defects")
        s["pending_defects"] = num(
            pending.get("count") if isinstance(pending, dict) else pending
        )
        cycles = d.get("scsi_start_stop_cycle_counter", {})
        s["start_stop_cycles"] = num(cycles.get("accumulated_start_stop_cycles"))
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
    if isinstance(test, str):
        test = {"string": test}
    elif isinstance(test, int):
        test = {"value": test}
    text = test.get("string")
    s["self_test"] = text if isinstance(text, str) else None
    s["self_test_code"] = num(test.get("value"))
    warning = self_test_advisory(
        test_protocol, s["self_test_code"], s["self_test"], test.get("passed")
    )
    s["status"] = assess(s, warning)
    if s["status"] == "UNKNOWN" and not s["error"]:
        s["error"] = "SMART health assessment missing"
    wwn = d.get("wwn", {})
    transport = (
        "SATA"
        if "sata_version" in d
        else "SAS"
        if "sas_protocol_port" in d
        else protocol
    )
    scsi_transport = d.get("scsi_transport_protocol")
    if isinstance(scsi_transport, dict):
        scsi_transport = (
            "SAS" if scsi_transport.get("value") == 6 else scsi_transport.get("name")
        )
    if isinstance(scsi_transport, str) and scsi_transport:
        transport = "SAS" if scsi_transport.startswith("SAS") else scsi_transport
    info = dict(
        model=d.get("model_name")
        or d.get("scsi_model_name")
        or d.get("scsi_product")
        or d.get("product"),
        manufacturer=d.get("scsi_vendor") or d.get("vendor"),
        serial=d.get("serial_number"),
        firmware=d.get("firmware_version")
        or d.get("scsi_revision")
        or d.get("revision"),
        transport=transport,
        wwn=".".join(str(wwn[k]) for k in ("naa", "oui", "id"))
        if all(k in wwn for k in ("naa", "oui", "id"))
        else d.get("logical_unit_id"),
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
