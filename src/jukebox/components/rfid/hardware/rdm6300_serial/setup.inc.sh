#!/usr/bin/env bash

source ../../../../../../installation/includes/02_helpers.sh || exit 1

echo "Entering setup.inc.sh"

debian_version=$(_get_debian_version_number) || exit $?
if ! [[ "$debian_version" =~ ^[0-9]+$ ]] || ! [ "$debian_version" -gt 0 ] 2>/dev/null; then
    echo "Unable to determine a valid Debian version; serial setup aborted." >&2
    exit 1
fi

if [ "$debian_version" -ge 12 ]; then
    boot_config_path=$(get_boot_config_path) || exit $?
else
    boot_config_path=/boot/config.txt
fi

if [ ! -f "$boot_config_path" ]; then
    echo "Boot configuration not found: $boot_config_path" >&2
    exit 1
fi

echo "Disabling login shell to be accessible over serial"
if [ "$debian_version" -ge 12 ]; then
    sudo raspi-config nonint do_serial_cons 1 || exit $?
    sudo raspi-config nonint do_serial_hw 0 || exit $?
else
    sudo raspi-config nonint do_serial 2 || exit $?
fi

echo "Enabling serial port hardware"
sudo raspi-config nonint set_config_var enable_uart 1 "$boot_config_path" || exit $?

echo -e "\nREBOOT for changes to take effect!\n"

