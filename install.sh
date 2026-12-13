#!/bin/sh
set -eu
case "${1:-}" in
  ''|--enable-logger) ;;
  *) echo 'Usage: sudo ./install.sh [--enable-logger]' >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || exit 2
[ "$(id -u)" -eq 0 ] || { echo 'Run as root.' >&2; exit 1; }
command -v python3 >/dev/null
command -v systemctl >/dev/null
base=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
for name in disk-temps disk-io disk-io-logger; do
    install -m 755 "$base/bin/$name" "/usr/local/sbin/$name"
done
install -m 644 "$base/systemd/disk-io-logger.service" /etc/systemd/system/disk-io-logger.service
systemctl daemon-reload
if [ "${1:-}" = '--enable-logger' ]; then
    systemctl enable disk-io-logger.service
    systemctl restart disk-io-logger.service
fi
echo 'Installed. Existing CSV files are preserved.'
echo 'Run disk-temps, disk-io, or systemctl status disk-io-logger.'
