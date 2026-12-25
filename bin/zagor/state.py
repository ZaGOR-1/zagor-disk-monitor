import asyncio
import time
from datetime import datetime
from threading import Event

from . import VERSION, linux, smart
from .history import summarize
from .metrics import FIELDS


async def observe(name, cfg):
    result = await smart.query(name, cfg)
    # Timestamp completion even if the UI is paused until much later.
    if result["status"] != "UNAVAILABLE":
        result["collected_at"] = datetime.now().astimezone().isoformat()
    return result


class Monitor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.devices = {}
        self.previous = {}
        self.io = {}
        self.health = {}
        self.tasks = {}
        self.due = {}
        self.errors = {}
        self.last = self.next_io = self.next_scan = 0
        self.history_task = None
        self.history_key = None
        self.next_history = 0
        self.stop = Event()

    def tick(self, now, once=False, poll=True):
        if now >= self.next_scan:
            try:
                devices = linux.discover(self.cfg)
                self.errors.pop("scan", None)
            except OSError:
                devices = {}
                self.errors["scan"] = "sysfs unavailable"
            for name, (identity, _) in self.devices.items():
                if devices.get(name, (None,))[0] != identity:
                    for cache in (self.previous, self.io, self.health, self.due):
                        cache.pop(name, None)
                    if name in self.tasks:
                        self.tasks[name].cancel()
            self.devices = devices
            self.next_scan = now + self.cfg.discovery_interval
        if now >= self.next_io:
            try:
                self.previous, self.io = linux.sample(
                    self.devices, self.previous, now - self.last
                )
                self.errors.pop("io", None)
                if self.io.keys() != self.devices.keys():
                    self.errors["io"] = "missing diskstats"
                    if not once:
                        self.next_scan = now
            except OSError:
                self.previous, self.io = {}, {}
                self.errors["io"] = "diskstats unavailable"
            self.last = now
            self.next_io = now + self.cfg.interval
        for name, task in list(self.tasks.items()):
            if not task.done():
                continue
            del self.tasks[name]
            if (
                task.cancelled()
                or name not in self.devices
                or task.identity != self.devices[name][0]
            ):
                continue
            result = task.result()
            current = linux.inspect_device(name)
            if not current or current[0] != task.identity:
                # A replacement can arrive between periodic discovery passes.
                for cache in (
                    self.devices,
                    self.previous,
                    self.io,
                    self.health,
                    self.due,
                ):
                    cache.pop(name, None)
                self.next_scan = now
                continue
            old = self.health.get(name)

            # On older kernels SMART may be the only source of a serial.
            if old:
                before, after = old.get("info", {}), result.get("info", {})
                if any(
                    before.get(k) and after.get(k) and before[k] != after[k]
                    for k in ("serial", "wwn")
                ):
                    self.previous.pop(name, None)
                    self.io.pop(name, None)
                    self.next_scan = now
                    old = None
            if old and old["status"] != "UNAVAILABLE" and result.get("error"):
                # Never suppress a new critical signal with a cached reading.
                if (
                    result["status"] == "UNAVAILABLE"
                    or (result["status"] == "UNKNOWN" and old["status"] != "UNKNOWN")
                    or (result["status"] == "WARNING" and old["status"] == "CRITICAL")
                ):
                    result = dict(old, freshness="STALE", error=result["error"])
            self.health[name] = result
            self.due[name] = now + self.cfg.smart_interval
        if not poll:
            return
        for name in sorted(self.devices, key=lambda n: self.due.get(n, 0)):
            if len(self.tasks) >= 2:
                break
            if once and name in self.health:
                continue
            if name not in self.tasks and now >= self.due.get(name, 0):
                task = asyncio.create_task(observe(name, self.cfg))
                task.identity = self.devices[name][0]
                self.tasks[name] = task

    def rows(self):
        rows = []
        for name, (_, info) in self.devices.items():
            health = (
                self.health.get(name) or dict(smart.unavailable(None), status="UNKNOWN")
            ).copy()
            extra = health.pop("info", {})
            details = {k: extra.get(k, v) if v is None else v for k, v in info.items()}
            if extra.get("transport") and (
                not details["transport"] or extra["transport"] in ("SATA", "SAS")
            ):
                details["transport"] = extra["transport"]
            temp = health["temperature_c"]
            thermal = (
                "UNKNOWN"
                if temp is None or health["freshness"] == "STALE"
                else "CRITICAL"
                if temp >= self.cfg.critical
                else "WARNING"
                if temp >= self.cfg.warning
                else "NORMAL"
            )
            io = dict.fromkeys(
                (*FIELDS[4:], "total_read_bytes", "total_write_bytes", "sample_s")
            )
            io.update(self.io.get(name, {}))
            rows.append(
                dict(
                    device=name,
                    info=details,
                    smart=health,
                    temperature_status=thermal,
                    io=io,
                )
            )
        return rows

    def history(self, key, now, paused=False):
        if self.history_task and self.history_task.cancelled():
            self.stop.set()
            self.history_task = None
            self.history_key = None
            return {"error": "History collection cancelled"}
        if paused:
            if (
                key == self.history_key
                and self.history_task
                and self.history_task.done()
            ):
                return self.history_task.result()
            return None
        if self.history_task and not self.history_task.done():
            if key != self.history_key:
                self.stop.set()
            return None
        if key != self.history_key or now >= self.next_history or self.stop.is_set():
            self.history_key = key
            self.stop = Event()
            self.next_history = now + 60
            self.history_task = asyncio.create_task(
                asyncio.to_thread(
                    summarize, self.cfg.history, *key, datetime.now(), self.stop
                )
            )
            return None
        return self.history_task.result()

    async def close(self):
        self.stop.set()
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        if self.history_task:
            await asyncio.gather(self.history_task, return_exceptions=True)


async def snapshot(m):
    m.tick(time.monotonic(), once=True)
    m.next_scan = float("inf")
    m.next_io = float("inf")
    while m.tasks:
        await asyncio.wait(m.tasks.values(), return_when=asyncio.FIRST_COMPLETED)
        m.tick(time.monotonic(), once=True)
    await asyncio.sleep(max(0, m.last + m.cfg.interval - time.monotonic()))
    m.next_scan = 0
    m.next_io = 0
    m.tick(time.monotonic(), once=True, poll=False)
    return dict(
        version=VERSION,
        timestamp=datetime.now().astimezone().isoformat(),
        errors=list(m.errors.values()),
        devices=m.rows(),
    )
