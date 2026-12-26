# Changelog

Notable changes to ZAGOR Disk Monitor are documented here.

## [1.2.0] - 2026-12-26

### Extended Storage Telemetry Update

- Show optional ATA Device Statistics in SMART Health and JSON, including lifetime host I/O, command counts and estimated SSD endurance.
- Keep vendor attributes and kernel counters separate. Cache standby-guarded log reads independently of SMART health. No CSV or service changes.
- Reuse explicit ATA/SAT types for optional probes. Skip unsafe or unknown types and retain SMART failure evidence while the observation is cached.
- The owner verified the upgrade from v1.1.1 on a five-drive Proxmox VE host. See [physical validation and limits](docs/monitor.md#proxmox-ve-validation).

## [1.1.1] - 2026-12-26

- Skip invalid UTF-8 history lines individually and keep new logger samples on one physical line when model names contain control characters.
- Preserve critical SMART evidence with malformed optional fields and harden legacy terminal output.
- Share kernel sampling and replacement detection with disk-io and the logger. Install all commands with their sibling Python modules.
- Require regular daily CSV files, bound history record size and display slow history results before refreshing.
- Correct SMART refresh scheduling across pauses and avoid redundant sort calculations.
- Add regression tests, a synthetic benchmark and a [maintenance audit](docs/audits/v1.1.1-code-quality-audit.md).

## [1.1.0] - 2026-12-26

- Fixed History rendering for unavailable directories and cancelled reads.
- Separated cached SMART freshness, reported health and advisory severity. Added SAS identification, cycle and defect counters and protocol-specific self-test handling.
- Added zagor-monitor with six curses views, configurable sampling and JSON snapshots.
- Added bounded SMART collection for ATA, SCSI/SAS and NVMe, independent temperature alerts and read-only CSV summaries.
- Shared diskstats calculations with disk-io-logger while preserving its CSV fields, service and command options.
- Extended the installer, Ubuntu checks, synthetic test suite and bilingual documentation.

## [1.0.0] - 2026-12-25

First versioned release of the existing Linux and Proxmox disk monitoring toolkit.

### Included

- `disk-temps`: SMART temperature display with color-coded status.
- `disk-io`: live I/O throughput, IOPS, latency, queue depth and utilization.
- `disk-io-logger`: daily CSV logging with configurable interval and retention.
- Installer and systemd service for background logging.
- Unit tests for I/O logger metrics, idle-device filtering and counter resets.

### Project improvements

- English and Ukrainian documentation with a real Proxmox screenshot.
- MIT license.
- GitHub Actions CI for unit tests and syntax checks.

The existing monitoring utilities and installer are unchanged.

[1.2.0]: https://github.com/ZaGOR-1/zagor-disk-monitor/releases/tag/v1.2.0
[1.1.1]: https://github.com/ZaGOR-1/zagor-disk-monitor/releases/tag/v1.1.1
[1.1.0]: https://github.com/ZaGOR-1/zagor-disk-monitor/releases/tag/v1.1.0
[1.0.0]: https://github.com/ZaGOR-1/zagor-disk-monitor/releases/tag/v1.0.0
