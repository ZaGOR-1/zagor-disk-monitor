import argparse
import configparser
import re
from pathlib import Path

from . import VERSION

DEVICE = re.compile(r"(?:sd|hd|vd)[a-z]+|nvme[0-9]+n[0-9]+")


def options(argv=None):
    p = argparse.ArgumentParser(description="ZAGOR read-only Linux disk monitor")
    p.add_argument("--version", action="version", version=f"zagor-monitor {VERSION}")
    p.add_argument(
        "--config", type=Path, help="INI file instead of /etc/zagor-monitor/config.ini"
    )
    p.add_argument("--json", action="store_true", help="sample once and print JSON")
    for flag in ("interval", "smart-interval", "discovery-interval", "timeout"):
        p.add_argument("--" + flag, metavar="SECONDS")
    p.add_argument("--device", action="append", help="kernel name, repeatable")
    p.add_argument("--no-color", action="store_true")
    a = p.parse_args(argv)
    defaults = dict(
        interval="2",
        smart_interval="45",
        discovery_interval="15",
        timeout="10",
        warning="45",
        critical="55",
        include="",
        exclude="",
        color="yes",
        ascii="no",
        history="/var/log/disk-io",
        skip_sleeping="no",
    )
    ini = configparser.ConfigParser(interpolation=None)
    ini["monitor"] = defaults
    try:
        try:
            with (a.config or Path("/etc/zagor-monitor/config.ini")).open(
                encoding="utf8"
            ) as f:
                ini.read_file(f)
        except FileNotFoundError:
            if a.config:
                raise
        c = ini["monitor"]
        if ini.sections() != ["monitor"] or set(c) - defaults.keys():
            p.error(
                "expected [monitor], unknown sections or options: "
                + str((ini.sections(), sorted(set(c) - defaults.keys())))
            )
        for k in (
            "interval",
            "smart_interval",
            "discovery_interval",
            "timeout",
            "warning",
            "critical",
        ):
            v = getattr(a, k, None)
            if v is None:
                v = c[k]
            try:
                n = float(v)
            except ValueError:
                p.error(f"{k}: expected a number")
            low, high = (-100, 200) if k in ("warning", "critical") else (0.2, 86400)
            if not low <= n <= high:
                p.error(f"{k} must be between {low} and {high}")
            setattr(a, k, n)
        if a.warning >= a.critical:
            p.error("warning must be below critical")
        for k in ("ascii", "color", "skip_sleeping"):
            setattr(a, k, c.getboolean(k))
        a.color = a.color and not a.no_color
        if not c["history"]:
            p.error("history directory is empty")
        a.history = Path(c["history"])
        for k in ("include", "exclude"):
            names = {v.strip() for v in c[k].split(",") if v.strip()}
            if a.device:
                names = set(a.device) if k == "include" else set()
            if not all(DEVICE.fullmatch(v) for v in names):
                p.error(f"invalid device in {k}")
            setattr(a, k, names)
    except (ValueError, OSError, configparser.Error) as e:
        p.error(str(e))
    return a
