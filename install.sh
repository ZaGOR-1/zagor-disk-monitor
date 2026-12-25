#!/bin/sh
set -eu
case "${1:-}" in
  ''|--enable-logger) ;;
  *) echo 'Usage: sudo ./install.sh [--enable-logger]' >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || exit 2
root=${DESTDIR:-}
if [ -z "$root" ]; then
    [ "$(id -u)" -eq 0 ] || { echo 'Run as root.' >&2; exit 1; }
    command -v systemctl >/dev/null
else
    [ -z "${1:-}" ] || exit 2
fi
command -v python3 >/dev/null
base=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
sbin="$root/usr/local/sbin"
install -d "$sbin/zagor" "$root/etc/systemd/system"
install -m 644 "$base"/bin/zagor/*.py "$sbin/zagor/"
for name in zagor-monitor disk-temps disk-io disk-io-logger; do
    install -m 755 "$base/bin/$name" "$sbin/$name"
done
install -m 644 "$base/systemd/disk-io-logger.service" "$root/etc/systemd/system/disk-io-logger.service"
[ -z "$root" ] || exit 0
systemctl daemon-reload
if [ "${1:-}" = '--enable-logger' ]; then
    systemctl enable disk-io-logger.service
    systemctl restart disk-io-logger.service
fi
echo 'Installed. Existing CSV files are preserved.'
echo 'Run zagor-monitor, disk-temps, disk-io, or systemctl status disk-io-logger.'
