# Changelog

Notable changes to ZAGOR Disk Monitor are documented here.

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

[1.0.0]: https://github.com/ZaGOR-1/zagor-disk-monitor/releases/tag/v1.0.0
