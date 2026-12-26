import asyncio
import socket
import time
from datetime import datetime

from . import VERSION, devstat
from .history import PERIODS

VIEWS = (
    "Overview",
    "SMART Health",
    "I/O Performance",
    "History",
    "Device Information",
    "Help",
)
SORT = ("device", "temperature", "utilization", "read", "write", "latency", "SMART")
RANK = {
    "CRITICAL": 5,
    "WARNING": 4,
    "UNAVAILABLE": 2,
    "UNKNOWN": 1,
    "PASSED": 0,
}
CYAN, GREEN, YELLOW, RED, GRAY = range(1, 6)
COLORS = {
    "PASSED": GREEN,
    "NORMAL": GREEN,
    "WARNING": YELLOW,
    "CRITICAL": RED,
}
HELP = [
    "Up / Down     Select disk       Enter     Device information",
    "Left / Right  Change view       Tab       Next view",
    "F1 or ?       Help              Esc       Previous view",
    "F2 Overview   F3 SMART          F4 I/O    F5 History",
    "s Sort        r Reverse         h Hide/show idle",
    "p Pause/resume     t History period     PgUp/PgDn Scroll",
    "q or Ctrl+C   Quit              -         No measurement",
    "",
    "Throughput in MiB/s. Latency in ms per completed operation.",
    "Busy time alone cannot indicate saturation on parallel disks.",
    "Temperature alerts are heuristics independent of SMART.",
    "STALE retains the last reading after a failed query.",
    "History uses kernel names. Identity can change across boots.",
]


def fmt(v):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def compact(value, width):
    if value is None:
        return "-".rjust(width)
    for digits in (2, 1, 0):
        text = f"{value:.{digits}f}"
        if len(text) <= width:
            return text.rjust(width)
    return f"{value:.0e}".rjust(width)


def size(b):
    if b is None:
        return "-"
    for unit in "BKMGTPE":
        if b < 1000 or unit == "E":
            return f"{b:.3g}{unit}"
        b /= 1000


def order(row, index):
    if index == 0:
        return row["device"]
    if index == 1:
        smart = row["smart"]
        return None if smart["freshness"] == "STALE" else smart["temperature_c"]
    if index == 6:
        return RANK[row["smart"]["status"]]
    io = row["io"]
    if index == 5:
        return max(
            (v for v in (io["read_await_ms"], io["write_await_ms"]) if v is not None),
            default=None,
        )
    return io[("util_pct", "read_mib_s", "write_mib_s")[index - 2]]


class State:
    def __init__(self):
        self.view = self.sort = self.period = self.scroll = 0
        self.stack = []
        self.selected = None
        self.reverse = self.paused = self.hide = False

    def visible(self, rows):
        if self.hide:
            rows = [
                r
                for r in rows
                if r["io"]["sample_s"] is None
                or any(
                    r["io"][k]
                    for k in (
                        "read_iops",
                        "write_iops",
                        "queue",
                        "util_pct",
                        "read_bytes",
                        "write_bytes",
                    )
                )
            ]
        known, missing = [], []
        for row in rows:
            key = order(row, self.sort)
            if key is None:
                missing.append(row)
            else:
                known.append((key, row))
        known.sort(key=lambda pair: pair[0], reverse=self.reverse)
        rows = [row for _, row in known] + missing
        if not any(r["device"] == self.selected for r in rows):
            self.selected = rows[0]["device"] if rows else None
        return rows

    def key(self, key, rows):
        if key in ("q", 3):
            return False
        targets = {
            "?": 5,
            "F1": 5,
            "F2": 0,
            "F3": 1,
            "F4": 2,
            "F5": 3,
            "enter": 4,
            "left": (self.view - 1) % 6,
            "right": (self.view + 1) % 6,
        }
        if key == "esc":
            self.view = self.stack.pop() if self.stack else 0
            self.scroll = 0
        elif key in targets and self.view != targets[key]:
            self.stack = (self.stack + [self.view])[-16:]
            self.view = targets[key]
            self.scroll = 0
        elif key in ("up", "down") and rows:
            idx = [r["device"] for r in rows].index(self.selected)
            self.selected = rows[(idx + (1 if key == "down" else -1)) % len(rows)][
                "device"
            ]
            self.scroll = 0
        elif key == "s":
            self.sort = (self.sort + 1) % len(SORT)
            self.reverse = bool(self.sort)
        elif key == "r":
            self.reverse = not self.reverse
        elif key == "p":
            self.paused = not self.paused
        elif key == "h":
            self.hide = not self.hide
        elif key == "t":
            self.period = (self.period + 1) % 4
        elif key == "pageup":
            self.scroll = max(0, self.scroll - 5)
        elif key == "pagedown":
            self.scroll += 5
        return True


def health_label(s):
    return s["status"] + (" STALE" if s.get("freshness") == "STALE" else "")


def host_volume(value):
    if value is None:
        return "N/A"
    for power, unit in ((4, "TB"), (3, "GB"), (2, "MB"), (1, "kB")):
        if value >= 1000**power:
            return f"{value / 1000**power:.3f} {unit}"
    return f"{value} B"


def ata_details(s):
    stats = s.get("ata_device_statistics") or {}
    source = stats.get("source")
    yield f"{'Data Source':<32} {source or 'N/A'}", CYAN
    if source:
        yield f"{stats['freshness']}  {stats.get('collected_at') or '-'}", GRAY
    if stats.get("error"):
        yield "ATA log: " + stats["error"], GRAY
    used = stats.get("endurance_used_pct")
    remaining = stats.get("endurance_remaining_pct")
    for label, value in (
        (
            "Endurance Used",
            "N/A" if used is None else ">=255%" if used == 255 else f"{used}%",
        ),
        (
            "Estimated Endurance Remaining",
            "N/A" if remaining is None else f"{remaining}%",
        ),
        ("Lifetime Host Reads", host_volume(stats.get("lifetime_host_bytes_read"))),
        ("Lifetime Host Writes", host_volume(stats.get("lifetime_host_bytes_written"))),
    ):
        yield f"{label:<32} {value}", GRAY if value == "N/A" else 0


def details(row, view, history, period, ascii_only):
    s, i, io = row["smart"], row["info"], row["io"]
    yield (
        f"{row['device']}   {health_label(s)}   {i['model'] or '-'}",
        YELLOW
        if s.get("freshness") == "STALE" and s["status"] != "CRITICAL"
        else COLORS.get(s["status"], GRAY),
    )
    if view == 3:
        yield f"{PERIODS[period]}  [t] period | Names may change across boots", CYAN
        if history is None:
            yield "Reading CSV history...", GRAY
        elif not history.get("samples"):
            yield (
                "No usable samples. Check disk-io-logger and directory access.",
                YELLOW,
            )
            yield history.get("error") or f"Skipped: {history.get('skipped', 0)}", GRAY
        else:
            d = history
            yield (
                f"{d['samples']} samples   {d['seconds']:.0f}s observed   {d['active_s']:.0f}s active intervals",
                GREEN,
            )
            yield "          Bytes             Avg MiB/s    Peak MiB/s   Await ms", CYAN
            for op in ("read", "write"):
                yield (
                    f"{op:<7}{d[op + '_bytes']:>18} {d[op + '_avg']:11.2f} {d[op + '_peak']:13.2f} {fmt(d[op + '_ms']):>10}",
                    GREEN,
                )
            yield f"Average busy {d['util']:.1f}%   Skipped {d['skipped']}", GREEN
            chars = ".:-=+*#@" if ascii_only else ".▁▂▃▄▅▆█"
            peak = max((v for v in d["graph"] if v), default=1)
            yield (
                "Recent R+W  "
                + "".join(
                    "?" if v is None else chars[0 if not v else 1 + round(6 * v / peak)]
                    for v in d["graph"]
                ),
                CYAN,
            )
            yield "Relative to recent peak | . idle bytes | ? gap", GRAY
        return
    if view == 4:
        data = dict(
            i,
            total_read_bytes=io["total_read_bytes"],
            total_write_bytes=io["total_write_bytes"],
        )
        if data["serial"]:
            data["serial"] = "***" + data["serial"][-4:]
    else:
        if s.get("error"):
            yield s["error"], YELLOW
        if s.get("collected_at"):
            yield "Observed " + s["collected_at"], GRAY
        for reason in s.get("advisories", []):
            yield "! " + reason, YELLOW
        if s.get("protocol") in devstat.PROTOCOLS:
            yield from ata_details(s)
        data = {
            k: v
            for k, v in s.items()
            if k
            not in (
                "error",
                "status",
                "advisories",
                "collected_at",
                "freshness",
                "ata_device_statistics",
                "ata_vendor_attributes",
                "smartctl_version",
                "smartctl_device_type",
            )
            and (v is not None or k in ("passed", "temperature_c", "self_test"))
        }
    for k, v in data.items():
        label = "SMART reported passed" if k == "passed" else k.replace("_", " ")
        if k == "media_wearout_indicator":
            label = "Vendor wear indicator (norm.)"
        elif k == "lifetime_remaining_pct":
            label = "Vendor lifetime remaining %"
        yield f"{label:<32} {fmt(v)}", GRAY if v is None else 0


def layout(m, state, width, height, now, ascii_only):
    all_rows = m.rows()
    rows = state.visible(all_rows)
    lines = []

    def add(text, color=0, selected=False):
        if width < 56 and "  " in text and state.view in (1, 4):
            text = " ".join(text.split())
        lines.append((text[: max(width - 1, 0)], color, selected))

    temps = [
        r["smart"]["temperature_c"]
        for r in all_rows
        if r["temperature_status"] != "UNKNOWN"
    ]
    levels = [{r["temperature_status"], r["smart"]["status"]} for r in all_rows]
    warn = sum("WARNING" in v and "CRITICAL" not in v for v in levels)
    crit = sum("CRITICAL" in v for v in levels)
    issues = sum(bool(r["smart"].get("error")) for r in all_rows)
    avg = f"{sum(temps) / len(temps):.1f}" if temps else "-"
    add(
        f"ZAGOR | DISK MONITOR {VERSION}   {socket.gethostname()[:16]}   {datetime.now():%Y-%m-%d %H:%M:%S}",
        CYAN,
    )
    add(
        f"{len(all_rows)} disks  {m.cfg.interval:g}s  Avg {avg}C  Max {fmt(max(temps, default=None))}C  Warn {warn}  Crit {crit}  Errors {issues + len(m.errors)}",
        RED if crit else YELLOW if warn or issues or m.errors else 0,
    )
    add(
        ("PAUSED  " if state.paused else "")
        + VIEWS[state.view]
        + "  |  Sort "
        + SORT[state.sort]
        + (" desc" if state.reverse else " asc")
        + ("  active only" if state.hide else "")
        + "  "
        + " ".join(m.errors.values()),
        CYAN,
    )
    idx = next((j for j, r in enumerate(rows) if r["device"] == state.selected), 0)
    room = max(0, height - 5)
    if state.view == 5 or not rows or state.view in (1, 3, 4):
        if state.view == 5:
            body = [(v, 0) for v in HELP]
        elif not rows:
            body = [("No visible disks. Check filters, /sys/block or press h.", YELLOW)]
        else:
            hist = (
                m.history((state.selected, state.period), now, state.paused)
                if state.view == 3
                else None
            )
            body = list(details(rows[idx], state.view, hist, state.period, ascii_only))
            if room > 1:
                # Keep freshness and severity visible while scrolling measurements.
                add(*body.pop(0))
                room -= 1
        state.scroll = min(state.scroll, max(0, len(body) - room))
        for line, color in body[state.scroll : state.scroll + room]:
            add(line, color)
    else:
        overview = state.view == 0
        narrow = width < 79
        model = max(7, min(28, width - 73))
        if narrow:
            add(
                " Device    C    SMART          Busy%"
                if overview
                else " Device     R MiB/s W MiB/s Busy%",
                CYAN,
            )
        elif overview:
            add(
                f" Device    {'Model':<{model}} Type  Size     C SMART          R MiB/s W MiB/s Busy%",
                CYAN,
            )
        else:
            add(
                " Device     R MiB/s W MiB/s  RIOPS  WIOPS   R-ms   W-ms  Queue  Busy%  Load",
                CYAN,
            )
        count = max(1, room - 2)
        first = max(0, min(idx - count // 2, len(rows) - count))
        for r in rows[first : first + count]:
            io, s, i = r["io"], r["smart"], r["info"]
            selected = r["device"] == state.selected
            prefix = (">" if selected else " ") + f"{r['device']:<9} "
            busy = io["util_pct"]
            rates = " ".join(compact(io[k], 7) for k in ("read_mib_s", "write_mib_s"))
            thermal = r["temperature_status"]
            status = s["status"]
            stale = s["freshness"] == "STALE"
            current_temp = None if stale else s["temperature_c"]
            alert = "!" if thermal in ("WARNING", "CRITICAL") else " "
            if overview:
                desc = (
                    ""
                    if narrow
                    else f"{(i['model'] or '-')[:model]:<{model}} {i['type'] or '-':4} {size(i['capacity_bytes']):>5} "
                )
                line = (
                    desc
                    + f"{compact(current_temp, 4)}{alert}{health_label(s):<14} "
                    + ("" if narrow else rates + " ")
                )
                color = (
                    RED
                    if "CRITICAL" in (status, thermal)
                    else YELLOW
                    if stale or "WARNING" in (status, thermal)
                    else COLORS.get(status, GRAY)
                )
            else:
                line = rates + " "
                if not narrow:
                    line += "".join(
                        compact(io[k], 6) + " "
                        for k in (
                            "read_iops",
                            "write_iops",
                            "read_await_ms",
                            "write_await_ms",
                            "queue",
                        )
                    )
                color = GRAY if busy is None else GREEN
            line = prefix + line + compact(busy, 6)
            length = min(18, width - len(line) - 2)
            if length >= 4 and busy is not None:
                n = max(0, min(length, round(length * busy / 100)))
                line += (
                    " "
                    + ("#" if ascii_only else "█") * n
                    + ("-" if ascii_only else "░") * (length - n)
                )
            add(line, color, selected)
        r = rows[idx]
        add(
            r["smart"].get("error")
            or f"{idx + 1}/{len(rows)}  {state.selected}  Read {size(r['io']['total_read_bytes'])}  Written {size(r['io']['total_write_bytes'])}  |  Enter details",
            GRAY,
        )
    lines = lines[: max(0, height - 2)]
    while len(lines) < height - 2:
        add("")
    if width < 65:
        add("Tab views  ? help  q quit", CYAN)
    else:
        add("Up/Down select  Tab views  Enter info  Esc back  ? help  q quit", CYAN)
    add(
        "F2 Overview  F3 SMART  F4 I/O  F5 History  s/r sort  p pause  h idle  PgDn",
        GRAY,
    )
    return lines[:height], rows


async def run(screen, m, c):
    try:
        c.curs_set(0)
    except c.error:
        pass
    c.set_escdelay(40)
    screen.nodelay(True)
    colors = {GRAY: c.A_DIM, CYAN: c.A_BOLD, RED: c.A_BOLD}
    if m.cfg.color and c.has_colors():
        try:
            c.use_default_colors()
            for j, col in enumerate(
                (
                    c.COLOR_CYAN,
                    c.COLOR_GREEN,
                    c.COLOR_YELLOW,
                    c.COLOR_RED,
                    c.COLOR_WHITE,
                ),
                1,
            ):
                c.init_pair(j, col, -1)
                colors[j] = c.color_pair(j) | (c.A_DIM if j == GRAY else 0)
        except c.error:
            pass
    ascii_only = m.cfg.ascii
    try:
        "█░▁".encode(screen.encoding)
    except UnicodeError:
        ascii_only = True
    keys = {
        c.KEY_UP: "up",
        c.KEY_DOWN: "down",
        c.KEY_LEFT: "left",
        c.KEY_RIGHT: "right",
        9: "right",
        10: "enter",
        13: "enter",
        c.KEY_ENTER: "enter",
        27: "esc",
        c.KEY_NPAGE: "pagedown",
        c.KEY_PPAGE: "pageup",
        **{c.KEY_F0 + i: f"F{i}" for i in range(1, 6)},
    }
    state = State()
    previous = []
    redraw = True
    deadline = 0
    rows = []
    while True:
        now = time.monotonic()
        if not state.paused:
            m.tick(now)
        if redraw or now >= deadline:
            deadline = now + 0.25
            h, w = screen.getmaxyx()
            lines, rows = layout(m, state, w, h, now, ascii_only)
            if previous != lines:
                screen.erase()
                for y, (line, color, sel) in enumerate(lines):
                    text = "".join(ch if ch.isprintable() else " " for ch in line)
                    try:
                        screen.addnstr(
                            y,
                            0,
                            text,
                            w - 1,
                            colors.get(color, 0) | (c.A_REVERSE if sel else 0),
                        )
                    except (UnicodeError, c.error):
                        pass
                screen.refresh()
                previous = lines
        key = screen.getch()
        redraw = key >= 0
        if key == c.KEY_RESIZE:
            previous = []
        if key >= 0 and not state.key(
            keys.get(key, chr(key) if 32 <= key < 256 else key), rows
        ):
            return
        await asyncio.sleep(0.08 if key < 0 else 0)
