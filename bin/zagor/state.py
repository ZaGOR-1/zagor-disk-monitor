import asyncio
import time
from datetime import datetime
from threading import Event

from . import VERSION, devstat, linux, smart
from .history import summarize
from .metrics import FIELDS

SMART_WORKERS = 2
HISTORY_INTERVAL = 60
DEVSTAT_INTERVAL = 3600  # ACS general statistics can update hourly.


class Monitor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.devices = {}
        self.previous = {}
        self.io = {}
        self.health = {}
        self.tasks = {}
        self.due = {}
        self.stats_due = {}
        self.errors = {}
        self.last = self.next_io = self.next_scan = 0
        self.history_task = None
        self.history_key = None
        self.next_history = None
        self.stop = Event()

    def tick(self, now: float, once=False, poll=True) -> None:
        if now >= self.next_scan:
            self._discover(now)
        if now >= self.next_io:
            self._sample(now, once)
        self._finish_polls(now, once)
        if poll and len(self.tasks) < SMART_WORKERS:
            self._start_polls(now, once)

    def _forget(self, name):
        for cache in (self.previous, self.io, self.health, self.due, self.stats_due):
            cache.pop(name, None)
        task = self.tasks.get(name)
        if task is not None:
            if task.done():
                del self.tasks[name]
                if not task.cancelled():
                    task.result()  # Discard obsolete data but surface programming errors.
            else:
                task.cancel()  # Keep its slot occupied until cleanup finishes.

    def _discover(self, now):
        try:
            devices = linux.discover(self.cfg)
            self.errors.pop("scan", None)
        except OSError:
            devices = {}
            self.errors["scan"] = "sysfs unavailable"
        for name, (identity, _) in self.devices.items():
            if devices.get(name, (None,))[0] != identity:
                self._forget(name)
        self.devices = devices
        self.next_scan = now + self.cfg.discovery_interval

    def _sample(self, now, once):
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

    async def _observe(self, name, identity, started):
        before = time.monotonic()
        result = await smart.query(name, self.cfg)
        if self.devices.get(name, (None,))[0] != identity:
            return None
        if result["status"] != "UNAVAILABLE":
            result["collected_at"] = datetime.now().astimezone().isoformat()
        if result["protocol"] in devstat.PROTOCOLS:
            refreshed = await self._statistics(name, result, started, before)
            if self.devices.get(name, (None,))[0] != identity:
                return None
            if refreshed:
                self.stats_due[name] = started + DEVSTAT_INTERVAL
            stats = result["ata_device_statistics"]
            if stats and stats.get("health_failure"):
                result["status"] = "CRITICAL"
                label = "SMART failure bits in ATA statistics response"
                result["advisories"].append(label if refreshed else label + " (cached)")
        # Keep the tick's clock origin and exclude time spent paused after completion.
        self.due[name] = started + (time.monotonic() - before) + self.cfg.smart_interval
        return result

    async def _statistics(self, name, result, started, before) -> bool:
        """Attach available statistics. Only a new attempt advances the deadline."""
        stats = result["ata_device_statistics"]
        if stats is not None:
            if stats["source"]:
                stats["collected_at"] = result["collected_at"]
            return True
        if result["error"] or result["exit_code"] & smart.OPEN_FAILURE:
            return False
        old = self.health.get(name, {})
        cached = old.get("ata_device_statistics")
        if (
            cached
            and started < self.stats_due.get(name, 0)
            and old.get("info") == result.get("info")
            and old.get("smartctl_device_type") == result.get("smartctl_device_type")
        ):
            result["ata_device_statistics"] = dict(cached)
            if cached["source"]:
                result["ata_device_statistics"]["freshness"] = "CACHED"
            return False
        if (result["smartctl_version"] or [])[:2] < [7, 3]:
            result["ata_device_statistics"] = devstat.unavailable(
                "requires standby guard from smartctl 7.3+"
            )
            return False
        current = linux.inspect_device(name)
        if not current or current[0] != self.devices[name][0]:
            return False
        remaining = self.cfg.timeout - (time.monotonic() - before)
        if remaining <= 0:
            return False
        stats = await smart.query_devstat(name, result, remaining)
        if stats["source"] or stats.get("health_failure"):
            stats["collected_at"] = datetime.now().astimezone().isoformat()
        result["ata_device_statistics"] = stats
        return True

    def _start_polls(self, now, once):
        for name in sorted(self.devices, key=lambda n: self.due.get(n, 0)):
            if len(self.tasks) >= SMART_WORKERS:
                break
            if once and name in self.health:
                continue
            if name not in self.tasks and now >= self.due.get(name, 0):
                self.tasks[name] = asyncio.create_task(
                    self._observe(name, self.devices[name][0], now)
                )

    def _finish_polls(self, now, once):
        for name, task in list(self.tasks.items()):
            if not task.done():
                continue
            del self.tasks[name]
            if task.cancelled():
                continue
            result = task.result()
            if result is None:
                continue
            current = linux.inspect_device(name)
            if not current or current[0] != self.devices[name][0]:
                self._forget(name)
                del self.devices[name]
                if not once:
                    self.next_scan = now
                continue
            self._accept(name, result, now)

    def _accept(self, name, result, now):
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

    def rows(self):
        rows = []
        for name, (_, info) in self.devices.items():
            health = (
                self.health.get(name) or dict(smart.unavailable(None), status="UNKNOWN")
            ).copy()
            stats = health.get("ata_device_statistics")
            if stats and stats["source"] and health["freshness"] == "STALE":
                health["ata_device_statistics"] = dict(stats, freshness="STALE")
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
        # A scan longer than the refresh period must still get displayed.
        if self.next_history is None:
            self.next_history = now + HISTORY_INTERVAL
        if key != self.history_key or now >= self.next_history or self.stop.is_set():
            self.history_key = key
            self.stop = Event()
            self.next_history = None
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
