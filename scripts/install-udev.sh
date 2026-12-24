#!/bin/sh
# Planetary Imager, Linux: lets the program open the cameras without root. Run it once, from the program's
# folder, then reconnect the cameras:
#
#     sudo ./install-udev.sh
#
# It installs the camera makers' udev rules (udev/*.rules) into /etc/udev/rules.d/. For QHY cameras also
# QHYCCD's firmware (into /lib/firmware/qhy/) and QHYCCD's firmware loader fxload (as /sbin/fxload): QHYCCD's
# rules run it to load the firmware into a camera when it is plugged in, and without it the camera does not
# show up at all. This is what QHYCCD's own install.sh does. An /sbin/fxload that differs is kept as
# /sbin/fxload.before-planetary-imager.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
if [ "$(id -u)" != 0 ]; then
    echo "Run it as root: sudo $0" >&2
    exit 1
fi

found=0
for r in "$here"/udev/*.rules; do
    [ -f "$r" ] || continue
    install -m 0644 "$r" /etc/udev/rules.d/
    echo "udev rules: /etc/udev/rules.d/$(basename "$r")"
    found=1
done
if [ "$found" = 0 ]; then
    echo "No udev rules in $here/udev" >&2
    exit 1
fi

qhy="$here/udev/qhy"
if [ -d "$qhy/firmware/qhy" ]; then
    mkdir -p /lib/firmware/qhy
    install -m 0644 "$qhy"/firmware/qhy/* /lib/firmware/qhy/
    echo "QHY firmware: /lib/firmware/qhy/"
fi
if [ -f "$qhy/fxload/fxload" ]; then
    if [ -f /sbin/fxload ] && ! cmp -s "$qhy/fxload/fxload" /sbin/fxload; then
        cp -p /sbin/fxload /sbin/fxload.before-planetary-imager
        echo "kept the old /sbin/fxload as /sbin/fxload.before-planetary-imager"
    fi
    install -m 0755 "$qhy/fxload/fxload" /sbin/fxload
    echo "QHY firmware loader: /sbin/fxload (GPL; its source is in $qhy/fxload/src)"
fi

if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules
    udevadm trigger
fi
echo "Done: reconnect the cameras."
