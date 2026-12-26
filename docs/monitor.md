# zagor-monitor 1.2.0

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

## ATA Device Statistics

On F3, lifetime host reads and writes come from the drive's log 04h. These firmware estimates may update slowly. Linux totals reset on device initialization and History covers only sampled CSV intervals. Neither supplies missing lifetime values. F3 uses decimal TB (10¹² bytes), distinct from TiB (2⁴⁰ bytes).

The monitor first runs the usual `smartctl -a -j` with the configured standby policy. It accepts inline statistics. Otherwise, after a successful ATA or ATA+SCSI response with `smart.smartctl_version` 7.3+, it can run `smartctl -j -i -d TYPE -n standby,2,2 -l devstat DEVICE` within the same worker and timeout budget. The optional command stops on standby or unsupported power checks. Device detection and bridge behavior can still wake disks. SAT over SAS or USB needs passthrough. Native SCSI/SAS and NVMe retain their own telemetry. Separate reads isolate optional log errors from SMART command errors.

The optional command reuses the primary response's `device.type` (JSON field `smart.smartctl_device_type`) exactly. Only `ata`, `sat`, `sat,12` and `sat,16` are accepted. Missing, automatic, invalid or controller-specific types leave optional statistics unavailable. There is no retry with autodetection or guessed bridge parameters. Explicit typing avoids a second autodetection before the standby check. The primary polling policy is unchanged. Hardware, firmware and bridges can still wake a disk. See [smartctl power checks](https://manpages.debian.org/trixie/smartmontools/smartctl.8.en.html).

If an optional response carries SMART failure bits 3 or 4, `smart.ata_device_statistics.health_failure` records the evidence. The assessment stays CRITICAL while that observation is reused, with a cached advisory. The primary `passed` and `exit_code` remain independent. A new optional observation replaces the previous evidence. A change of device identity or detected type prevents cache reuse.

The running monitor caches attempts for an hour per device, including unsupported logs. Each new `--json` process starts with an empty cache. `smart.ata_device_statistics` is null when absent or unqueried. Its `source`, `collected_at` (ISO), `freshness` (FRESH, CACHED, STALE after a failed SMART refresh, or UNAVAILABLE), `exit_code` and `error` describe the log independently. Missing metrics are null (N/A on F3). Zero is a measurement.

- Page 01h offsets 08h through 30h in steps of eight give `lifetime_power_on_resets`, `power_on_hours`, `logical_sectors_written`, `write_commands`, `logical_sectors_read` and `read_commands`. Only supported, valid entries count. `lifetime_host_bytes_read` and `lifetime_host_bytes_written` multiply sector counts by `logical_sector_bytes` from the same ATA IDENTIFY response (power of two, 512–65536 bytes). Physical sector size and diskstats units never substitute for missing geometry.
- Page 07h offset 08h supplies `endurance_used_pct`. At 255, `endurance_saturated` is true (at least 255%). `endurance_remaining_pct` is max(0, 100 − used). Reaching 100% does not establish failure or predict time to failure. Health thresholds and the reported temperature stay unchanged. Sensor accuracy depends on hardware.
- F3 uses this standard estimate. `smart.ata_vendor_attributes` preserves available name, normalized and raw values for IDs 231, 233, 241 and 242. A normalized 100 need not mean 100% remaining. Transfer units vary by vendor. Existing vendor fields and NVMe `percentage_used` stay separate.

[T13 ACS-3 A.5](https://people.freebsd.org/~imp/asiabsdcon2015/works/d2161r5-ATAATAPI_Command_Set_-_3.pdf#page=421) · [smartmontools 7.5](https://github.com/smartmontools/smartmontools/blob/RELEASE_7_5/smartmontools/ataprint.cpp#L1831-L1940)

## Proxmox VE validation

For the 2026-12-26 release, the owner tested commit `f4df3ce` on a Lenovo ThinkStation D30 running Proxmox VE with kernel 7.0.14-35-pve, Python 3.13.5 and smartctl 7.5. The owner backed up v1.1.1 and upgraded successfully (exit code 0, installed version 1.2.0). The I/O logger stayed active without a restart. The separate hwmon installation remained at 1.5.1.

The owner accepted the interactive interface. The monitor detected five drives and completed a JSON snapshot with zero collection errors. Three drives supplied usable ATA Device Statistics.

- The Toshiba HDWD110 and DT01ACA050 reported lifetime host reads and writes. The existing Toshiba CRC warning remained visible.
- The HyperX Fury 3D reported 31% endurance used, giving an estimated 69% remaining.
- The Seagate ST3500413AS lacked log 04h. The monitor showed unavailable statistics without reporting a collection error.
- Native HGST SAS SMART monitoring continued to work.

The owner did not force a physical disk into standby. No controller-independent guarantee against wakeups is possible. Automated tests covered NVMe. The owner did not test physical NVMe hardware on this server. Firmware determines the accuracy of temperature and endurance estimates. Extended reliability testing remains outstanding.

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
