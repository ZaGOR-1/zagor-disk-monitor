# ZAGOR Disk Monitor

[Українська](README.uk.md)

A lightweight set of Linux disk monitoring utilities for bare-metal servers, including Proxmox VE. Originally built for a Lenovo ThinkStation D30 with SATA SSDs, SATA HDDs and a SAS HDD. No third-party Python packages required.

## Components

| Utility | Purpose | Default interval |
|---|---|---|
| `disk-temps` | SMART temperatures and color-coded status | One shot |
| `disk-io` | Live read/write throughput, latency, IOPS, queue and utilization | 2 s |
| `disk-io-logger` | Daily CSV history from kernel counters | 10 s |
| `disk-io-logger.service` | Background collection with systemd | On boot when enabled |

## Installation (Debian / Proxmox VE)

Run on the Linux host, not inside a VM or container. Root privileges are needed for SMART queries and system installation.

```sh
apt install python3 smartmontools
sudo ./install.sh --enable-logger
```

On Proxmox's root shell omit `sudo`. The installer replaces existing copies of these three commands and the unit file. Back up any local modifications first. Existing CSV files are not removed by the installer; the logger's normal retention policy still applies. To install without starting or restarting the logger, run `sudo ./install.sh` without the flag. If the logger is already running, it will continue running until explicitly restarted.

## Usage

```sh
sudo disk-temps
sudo watch -c -t -n 30 disk-temps
sudo disk-temps sda

disk-io
disk-io sda
disk-io sda sdd sde
```

Press Ctrl+C to exit the live display. Use a terminal at least 105 columns wide. `disk-temps --no-color` disables ANSI colors. Temperature warnings (45/55 °C) and I/O utilization colors (60/90%) are heuristic, not device specifications or failure diagnoses. SMART access may require controller-specific options on RAID/USB hardware; those are not implemented. Some devices may not expose temperatures.

## Background logging

```sh
systemctl status disk-io-logger --no-pager
journalctl -u disk-io-logger -n 30 --no-pager
ls -lh /var/log/disk-io/
tail -n 20 /var/log/disk-io/$(date +%F).csv
```

The first sample is produced after one interval. Daily files use the host's local date and timestamps include the UTC offset. The default retention is 14 calendar days (including today); the logger deletes older date-named CSVs in its own directory. Store only logger files there. Idle disks are included by default. To change settings, run `systemctl edit disk-io-logger` and enter:

```ini
[Service]
ExecStart=
ExecStart=/usr/local/sbin/disk-io-logger --interval 10 --retention 14 --active-only
```

Then run `systemctl restart disk-io-logger`. Remove `--active-only` to retain idle periods for accurate time averages. A standalone sample, separate from the service, can be taken with `disk-io-logger --interval 2 --once --directory /tmp/disk-io-sample`.

### CSV fields

| Field | Meaning |
|---|---|
| `timestamp`, `sample_s` | End of sample (ISO 8601 with offset), measured duration in seconds |
| `device`, `model` | Kernel device name and model reported by sysfs |
| `read_mib_s`, `write_mib_s` | Throughput in MiB/s (1 MiB = 1,048,576 bytes) |
| `read_iops`, `write_iops` | Completed read/write operations per second |
| `read_await_ms`, `write_await_ms` | Mean latency in ms; blank if no completed operations |
| `queue` | Average number of outstanding I/Os |
| `util_pct` | Kernel I/O busy time as a percentage of elapsed time |
| `read_bytes`, `write_bytes` | Exact byte deltas for the interval |

Sum the byte deltas to get observed traffic; weight throughput and utilization by `sample_s` for averages. Latency averages should be weighted by the respective I/O counts. Do not treat a gap in logs as zero activity. Intervals crossing midnight are assigned to their ending date. Device names can change across boots, so confirm identity before comparing histories. The scripts select common block-device names, not hardware identity; virtual devices may also appear. `/proc/diskstats` includes kernel-level I/O, not application-level or guaranteed physical media throughput. Utilization near 100% is not a universal saturation test for parallel devices, and high latency alone does not prove drive failure. No SMART health diagnosis is performed.

## Stop / remove

```sh
systemctl disable --now disk-io-logger.service
rm -f /etc/systemd/system/disk-io-logger.service
systemctl daemon-reload
rm -f /usr/local/sbin/disk-temps /usr/local/sbin/disk-io /usr/local/sbin/disk-io-logger
```

Existing logs remain in `/var/log/disk-io/`. No license has been selected yet; choose one before accepting external contributions or granting reuse rights.
