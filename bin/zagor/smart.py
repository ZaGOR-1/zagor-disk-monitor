import asyncio
import json
import math

from . import devstat
from .metrics import DEVICE

# smartctl exit status is a bit mask. Bits 3 and 4 carry failure
# evidence even when another command failed or the JSON is incomplete.
HEALTH_FAILURE = 0x08 | 0x10
OPEN_FAILURE = 0x01 | 0x02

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
    "ata_device_statistics",
    "ata_vendor_attributes",
    "smartctl_version",
    "smartctl_device_type",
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
    if type(v) is int and v.bit_length() <= 128:
        return v
    if type(v) is float and math.isfinite(v) and abs(v) < 2**128:
        return v
    return None


def section(value) -> dict:
    """Optional smartctl groups may be absent, null or the wrong JSON type."""
    return value if isinstance(value, dict) else {}


def table(group) -> list:
    rows = section(group).get("table")
    return rows if isinstance(rows, list) else []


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
    if s["passed"] is False or code & HEALTH_FAILURE or s["critical_warning"]:
        return "CRITICAL"
    if reasons:
        return "WARNING"
    if code & 4 or s["passed"] is None:
        return "UNKNOWN"
    return "PASSED"


def ata_fields(d, s):
    for entry in table(d.get("ata_smart_attributes")):
        attr = section(entry)
        name = attr.get("name")
        number = attr.get("id")
        if type(number) is int and number in (231, 233, 241, 242):
            if s["ata_vendor_attributes"] is None:
                s["ata_vendor_attributes"] = {}
            s["ata_vendor_attributes"][str(number)] = dict(
                name=name if isinstance(name, str) else None,
                normalized=num(attr.get("value")),
                raw=num(section(attr.get("raw")).get("value")),
            )
        key = ATA.get(name) if isinstance(name, str) else None
        if key:
            value = (
                attr.get("value")
                if key in ("media_wearout_indicator", "lifetime_remaining_pct")
                else section(attr.get("raw")).get("value")
            )
            s[key] = num(value)
    log = section(d.get("ata_smart_self_test_log"))
    tests = table(log.get("extended")) or table(log.get("standard"))
    latest = (
        section(tests[0])
        if tests
        else section(section(d.get("ata_smart_data")).get("self_test"))
    )
    return latest.get("status")


def scsi_fields(d, s):
    pending = d.get("scsi_pending_defects")
    s["pending_defects"] = num(
        pending.get("count") if isinstance(pending, dict) else pending
    )
    cycles = section(d.get("scsi_start_stop_cycle_counter"))
    s["start_stop_cycles"] = num(cycles.get("accumulated_start_stop_cycles"))
    s["grown_defects"] = num(d.get("scsi_grown_defect_list"))
    errors = section(d.get("scsi_error_counter_log"))
    for direction in ("read", "write", "verify"):
        row = section(errors.get(direction))
        for key in ("total_errors_corrected", "total_uncorrected_errors"):
            s[direction + "_" + key] = num(row.get(key))
    latest = section(d.get("scsi_self_test_0")) or section(d.get("scsi_self_test_1"))
    return latest.get("result")


def parse(d, code):
    if code < 0 or (code & OPEN_FAILURE and not code & HEALTH_FAILURE):
        return unavailable(
            f"smartctl {code}: check access, standby or device support", code
        )
    nv = section(d.get("nvme_smart_health_information_log"))
    passed = section(d.get("smart_status")).get("passed")
    temp = num(section(d.get("temperature")).get("current"))
    device = section(d.get("device"))
    protocol = device.get("protocol")
    device_type = device.get("type")
    if protocol is not None and not isinstance(protocol, str):
        protocol = None
    if (
        section(d.get("smart_support")).get("available") is False
        and passed is None
        and not code & HEALTH_FAILURE
    ):
        return unavailable("SMART unsupported", code)
    s = dict(
        dict.fromkeys(FIELDS),
        protocol=protocol,
        smartctl_device_type=device_type if isinstance(device_type, str) else None,
        freshness="FRESH",
        advisories=[],
        temperature_c=temp if temp is not None else num(nv.get("temperature")),
        passed=passed if type(passed) is bool else None,
        exit_code=code,
        power_on_hours=num(
            section(d.get("power_on_time")).get("hours", nv.get("power_on_hours"))
        ),
        power_cycles=num(d.get("power_cycle_count", nv.get("power_cycles"))),
        self_test=None,
        error="partial SMART command failure" if code & 4 else None,
    )
    version = section(d.get("smartctl")).get("version")
    if (
        isinstance(version, list)
        and len(version) >= 2
        and all(type(n) is int and n >= 0 for n in version)
    ):
        s["smartctl_version"] = version
    test = {}
    test_protocol = "ATA"
    if nv or protocol == "NVMe":
        test_protocol = "NVMe"
        for k in NVME:
            s[k] = num(nv.get(k))
        tests = table(d.get("nvme_self_test_log"))
        if tests:
            test = section(tests[0]).get("self_test_result")
    elif protocol in ("SCSI", "SAS") or (
        protocol not in devstat.PROTOCOLS and any(k.startswith("scsi_") for k in d)
    ):
        test_protocol = "SCSI"
        test = scsi_fields(d, s)
    else:
        test = ata_fields(d, s)
        if protocol in devstat.PROTOCOLS and "ata_device_statistics" in d:
            s["ata_device_statistics"] = devstat.parse(d, code)
    if isinstance(test, str):
        test = {"string": test}
    elif isinstance(test, int):
        test = {"value": test}
    test = section(test)
    text = test.get("string")
    s["self_test"] = text if isinstance(text, str) else None
    s["self_test_code"] = num(test.get("value"))
    warning = self_test_advisory(
        test_protocol, s["self_test_code"], s["self_test"], test.get("passed")
    )
    s["status"] = assess(s, warning)
    if s["status"] == "UNKNOWN" and not s["error"]:
        s["error"] = "SMART health assessment missing"
    s["info"] = device_info(d, protocol)
    return s


def device_info(d, protocol):
    wwn = section(d.get("wwn"))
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
        if all(type(wwn.get(k)) in (int, str) for k in ("naa", "oui", "id"))
        else d.get("logical_unit_id"),
    )
    return {k: v for k, v in info.items() if isinstance(v, str) and v}


async def _run(name, args, timeout):
    """Both reads use the same cancellation, timeout and JSON boundaries."""
    if not DEVICE.fullmatch(name):
        raise ValueError("invalid device")
    proc = await asyncio.create_subprocess_exec(
        *args,
        "/dev/" + name,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()
    try:
        data = json.loads(out)
    except (ValueError, RecursionError):
        data = None
    return proc.returncode, data if isinstance(data, dict) else None


async def query(name, cfg):
    if not DEVICE.fullmatch(name):
        return unavailable("invalid device")
    args = ["smartctl", "-a", "-j"]
    if cfg.skip_sleeping:
        args.extend(["-n", "standby"])
    try:
        code, data = await _run(name, args, cfg.timeout)
    except asyncio.TimeoutError:
        return unavailable("SMART timeout")
    except OSError as e:
        return unavailable(e.strerror or "cannot run smartctl")

    if code < 0 or (code & OPEN_FAILURE and not code & HEALTH_FAILURE):
        return parse({}, code)
    if isinstance(data, dict):
        return parse(data, code)
    if code & HEALTH_FAILURE:
        result = parse({}, code)
        result["error"] = "invalid smartctl JSON"
        return result
    return unavailable("invalid smartctl JSON", code)


async def query_devstat(name, primary, timeout):
    # A log failure and a genuine SMART command failure both set bit 2.
    # Isolate this read. Fail closed if CHECK POWER MODE is unsupported.
    # Autodetection can spin up a disk before -n takes effect. Never infer
    # bridge parameters or fall back to automatic detection.
    device_type = primary.get("smartctl_device_type")
    if device_type not in ("ata", "sat", "sat,12", "sat,16"):
        return devstat.unavailable("no safe explicit ATA/SAT device type")
    args = [
        "smartctl",
        "-j",
        "-i",
        "-d",
        device_type,
        "-n",
        "standby,2,2",
        "-l",
        "devstat",
    ]
    try:
        code, data = await _run(name, args, timeout)
    except asyncio.TimeoutError:
        return devstat.unavailable("statistics timeout")
    except OSError:
        return devstat.unavailable("statistics command unavailable")
    if code < 0 or (code & OPEN_FAILURE and not code & HEALTH_FAILURE):
        return devstat.unavailable("standby, inaccessible or unsupported", code)
    doc = data or {}
    protocol = section(doc.get("device")).get("protocol")
    if protocol is not None and protocol not in devstat.PROTOCOLS:
        return devstat.unavailable("ATA identity unavailable", code)
    info = device_info(doc, protocol)
    old = primary.get("info", {})
    keys = ("serial", "wwn", "model")
    if any(old.get(k) and info.get(k) and info[k] != old[k] for k in keys):
        return devstat.unavailable("ATA identity changed", code)
    if data is None:
        result = devstat.unavailable("invalid statistics JSON", code)
    elif protocol is None or any(old.get(k) and not info.get(k) for k in keys):
        result = devstat.unavailable("ATA identity unavailable", code)
    else:
        result = devstat.parse(data, code)
        if code & 4:
            result["error"] = "partial statistics command failure"
    # Keep evidence with the observation, including when JSON is incomplete.
    # Rejected replies from another device never reach this point.
    result["health_failure"] = bool(code & HEALTH_FAILURE)
    return result
