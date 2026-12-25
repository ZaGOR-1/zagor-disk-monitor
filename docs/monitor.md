# zagor-monitor 1.1.1

[Українська](monitor.uk.md)

Use Python 3.10+ on Linux with curses and JSON-capable smartmontools. Run `sudo ./install.sh` from the checkout. For a local run use `python3 bin/zagor-monitor`. The monitor never requests elevation, starts tests or manages services.

```sh
sudo zagor-monitor
zagor-monitor --help
zagor-monitor --version
zagor-monitor --interval 2 --smart-interval 30 --device sdd --no-color
zagor-monitor --json
```

## Navigation

| Keys | Action |
|---|---|
| Up / Down, Enter, Esc | Select disk, inspect device, go back |
| Left / Right, Tab | Cycle views |
| F1 or ?, F2, F3, F4, F5 | Help, Overview, SMART Health, I/O Performance, History |
| s, r | Cycle name, temperature, utilization, read, write, higher mean latency, SMART severity. Reverse direction with r |
| p, h | Pause/resume live collection, hide/show idle disks |
| t, PgUp/PgDn | Cycle history period, scroll long detail pages |
| q, Ctrl+C | Quit |

History reads existing logger CSVs by **kernel name**, which can refer to different drives across boots or swaps. Periods use sample end times for today (local), rolling 24 hours, rolling 7 days and all retained files. The graph scales recent combined throughput to its peak. A dot means zero bytes and ? indicates a detected gap. Active seconds count entire intervals with activity. Latency weights use rounded IOPS times duration. Missing samples and active-only logs limit coverage. No historical SMART or temperatures are available.

## Configuration

Copy [config.ini.example](../config.ini.example) to `/etc/zagor-monitor/config.ini` if desired. CLI overrides the selected file (`--config PATH` replaces the default path), then built-in defaults apply. Use section `[monitor]`. Times in seconds (0.2–86400) default to 2 for I/O, 45 for SMART, 15 for discovery and 10 for timeout. CLI equivalents include `--discovery-interval` and `--timeout`. Keep SMART polling infrequent. Warning and critical temperatures are adjustable heuristics in °C (45 and 55, warning below critical). Use comma-separated kernel names for include/exclude. Empty include selects all, exclude wins, repeated `--device` replaces both lists. Use yes/no for color, ascii and skip_sleeping. The latter requests `smartctl -n standby`. Detection and controller behavior can still wake disks. The history path defaults to `/var/log/disk-io`.

## Snapshot contract

`--json` waits for a measured interval and one SMART pass, whichever takes longer. Output includes version, timestamp (local ISO 8601 with offset), errors (collection messages) and devices. Each item includes device (kernel name), temperature_status (NORMAL, WARNING, CRITICAL or UNKNOWN), and three objects. Missing measurements are null. Treat JSON as sensitive because it includes identifiers.

- `info` includes path, model, manufacturer, serial, wwn, firmware, type, transport, rotational (boolean), capacity_bytes, logical_sector_bytes and physical_sector_bytes.
- `io` uses [CSV metric names and units](../README.md#csv-fields) including sample_s and interval byte deltas. total_read_bytes and total_write_bytes are cumulative kernel counters since initialization.
- `smart` includes status, passed (reported boolean), protocol, collected_at (ISO), error, exit_code (bitmask), temperature_c, power_on_hours, power_cycles and self_test (latest result). ATA counts include reallocated_sectors, pending_sectors, offline_uncorrectable, reported_uncorrectable, crc_errors and wear_leveling_count. media_wearout_indicator is vendor-normalized and lifetime_remaining_pct is percent. NVMe reports percentage_used, available_spare and available_spare_threshold in percent, media_errors as a count and critical_warning as a bitmask. SAS reports grown_defects and read_, write_ or verify_ followed by total_errors_corrected or total_uncorrected_errors (counts).

## Interpretation and troubleshooting

The SMART view and JSON distinguish three independent signals.

- `smart.passed` is the drive's reported overall result (true, false or null). `smart.status` is the monitor's assessment. PASSED requires an explicit pass. A negative result, a current failing pre-failure attribute or an NVMe critical warning gives CRITICAL. UNKNOWN means an incomplete assessment. UNAVAILABLE means no usable observation. Temperature alerts (!) are separate.
- WARNING draws attention to the reasons in `smart.advisories`. A drive can report true and still have reallocated sectors, grown defects, CRC errors, pending defects, self-test errors or wear concerns. Historical counts alone do not establish a current failure. Compare successive snapshots of the same physical device for increases. The CSV logger records I/O only. Corrected SAS error counts alone do not trigger an alert. `self_test_code` is the raw latest result alongside `self_test` text. ATA uses the upper nibble. SCSI and NVMe use distinct result codes. An aborted or running test does not itself indicate failure. A log warning may refer to an earlier test.
- `smart.freshness` is FRESH, STALE or UNAVAILABLE. After a failed refresh, STALE marks cached measurements, assessment, reported result and `collected_at` (query completion time). `error` describes the latest problem. A cached CRITICAL remains visible. The overview hides stale temperatures and excludes them from statistics and temperature sorting. Pausing freezes the view while outstanding queries can finish.

SCSI/SAS `start_stop_cycles` counts spindle start/stop cycles independently of `power_cycles`. `pending_defects` and `grown_defects` are counts. The logical unit ID can supply `info.wwn` when sysfs lacks an identifier. The parser and sanitized fixture structures follow the upstream [7.4](https://github.com/smartmontools/smartmontools/blob/RELEASE_7_4/smartmontools/scsiprint.cpp) and [7.5](https://github.com/smartmontools/smartmontools/blob/RELEASE_7_5/smartmontools/scsiprint.cpp) SCSI JSON writers.

- For missing SMART check permissions, smartmontools, standby and controller passthrough. SATA HDD/SSD, SAS HDD and NVMe SSD coverage depends on firmware and smartctl. ATA fields use recognized names. RAID/USB overrides and older text-only output are unsupported. Virtual devices may appear.
- For blank history check the directory permissions and logger status. Use the main README for optional service setup. For display issues check TERM, try UTF-8, ascii=yes or --no-color. Use 80×24 or larger for full tables. Add /usr/local/sbin to PATH if needed.
- In `bin/zagor`, config validates options, linux discovers sysfs identity and samples diskstats, metrics shares arithmetic with the logger, smart runs up to two asynchronous queries, history streams CSV on one worker, state schedules collection and ui renders curses. Disk generation, sysfs inode and available identifiers invalidate baselines. An undetected swap with indistinguishable identifiers can remain ambiguous.
- Run the [developer checks](../README.md#development-and-tests) with synthetic fixtures. The Linux pseudo-terminal test checks terminal restoration without querying disks.


## v1.1.1 compatibility

Install the utilities together with `install.sh`. The sibling `zagor/` directory is required by `disk-io`, `disk-io-logger` and `zagor-monitor`. The first sample after a detected replacement establishes a new baseline. Use a trusted log directory. Daily CSVs must be regular files. The logger refuses to append through symbolic links or pipes. History skips these files, incomplete records and lines over 131072 characters including the line ending.

The logger replaces nonprinting model characters with spaces and preserves CSV quoting. History skips individual lines with invalid UTF-8. It does not reassemble older multiline records or rewrite files.
