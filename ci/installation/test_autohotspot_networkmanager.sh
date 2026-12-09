#!/usr/bin/env bash
# Tests the NetworkManager autohotspot script and its installer routine without
# touching the real network: nmcli, iw, rfkill, systemctl and sleep are simulated.
set -uo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SCRIPT="$ROOT/resources/autohotspot/NetworkManager/autohotspot"
TEST_ROOT=$(mktemp -d)
trap 'rm -rf "$TEST_ROOT"' EXIT
BIN="$TEST_ROOT/bin"; STATE="$TEST_ROOT/state"; NMDIR="$TEST_ROOT/nm"
mkdir -p "$BIN" "$STATE" "$NMDIR"

# ---------------------------------------------------------------- stubs
cat > "$BIN/nmcli" <<'EOF'
#!/usr/bin/env bash
S="$STATE_DIR"
echo "nmcli $*" >> "$S/calls.log"
args=("$@")
if [[ "${args[0]}" == "-w" ]]; then args=("${args[@]:2}"); fi
case "${args[*]}" in
    "-t --escape no -f TYPE,NAME connection show")
        sed 's/|/:/;s/|.*//' "$S/profiles"
        [[ -f "$NM_DIR/Hotspot_Test.nmconnection" ]] && echo "802-11-wireless:Hotspot_Test"
        echo "802-3-ethernet:Wired connection 1"; exit 0 ;;
    "-t --escape no -f NAME connection show")
        cut -d'|' -f2 "$S/profiles"
        [[ -f "$NM_DIR/Hotspot_Test.nmconnection" ]] && echo "Hotspot_Test"; exit 0 ;;
    "-g 802-11-wireless.mode connection show "*)  awk -F'|' -v n="${args[4]}" '$2==n{print $3}' "$S/profiles"; exit 0 ;;
    "-g 802-11-wireless.ssid connection show "*)  awk -F'|' -v n="${args[4]}" '$2==n{print $4}' "$S/profiles"; exit 0 ;;
    "-g 802-11-wireless.hidden connection show "*) awk -F'|' -v n="${args[4]}" '$2==n{print $5}' "$S/profiles"; exit 0 ;;
    "-g GENERAL.CONNECTION device show wlan0") cat "$S/active"; exit 0 ;;
    "-g GENERAL.STATE device show wlan0")      echo "$(cat "$S/state") (x)"; exit 0 ;;
    "device show wlan0") exit 0 ;;
    "connection reload") exit 0 ;;
    "connection delete "*) rm -f "$NM_DIR/${args[2]}.nmconnection"; exit 0 ;;
    "connection down "*) echo "--" > "$S/active"; echo 30 > "$S/state"; exit 0 ;;
    "connection up "*)
        name="${args[2]}"
        if [[ "$name" == "Hotspot_Test" ]] || grep -qxF -- "$name" "$S/upok"; then
            echo "$name" > "$S/active"; echo 100 > "$S/state"; exit 0
        fi
        exit 4 ;;
esac
echo "unexpected nmcli call: $*" >&2; exit 99
EOF
cat > "$BIN/iw" <<'EOF'
#!/usr/bin/env bash
case "$*" in
    "dev wlan0 station dump") for _ in $(seq 1 "$(cat "$STATE_DIR/clients")"); do echo "Station aa:bb:cc:dd:ee:ff (on wlan0)"; done ;;
    "dev wlan0 scan ap-force") sed 's/^/\tSSID: /' "$STATE_DIR/scan" ;;
esac
exit 0
EOF
cat > "$BIN/rfkill" <<'EOF'
#!/usr/bin/env bash
echo "unblocked unblocked"
EOF
cat > "$BIN/systemctl" <<'EOF'
#!/usr/bin/env bash
echo "systemctl $*" >> "$STATE_DIR/calls.log"
[[ "$*" == "is-active --quiet NetworkManager" ]] && exit 0
exit 0
EOF
cat > "$BIN/sleep" <<'EOF'
#!/usr/bin/env bash
# a pending "autoconnect" completes while the script waits
if [[ -f "$STATE_DIR/connect_on_sleep" ]]; then
    cat "$STATE_DIR/connect_on_sleep" > "$STATE_DIR/active"; echo 100 > "$STATE_DIR/state"
fi
exit 0
EOF
chmod +x "$BIN"/*

PASSWORD='s3cret"pw$x\y'"'"'z!'   # awkward characters on purpose
write_conf() { # grace seconds
    {
        echo "AP_WIFI_INTERFACE=wlan0"
        echo "AP_PROFILE=Hotspot_Test"
        printf 'AP_SSID=%q\n' "Box AP"
        printf 'AP_PASSWORD=%q\n' "$PASSWORD"
        echo "AP_IP=10.0.0.1"
        echo "AP_GRACE_SECONDS=$1"
    } > "$TEST_ROOT/ap.conf"
    chmod 600 "$TEST_ROOT/ap.conf"
}

fails=0
fail() { echo "FAIL: $*"; fails=$((fails + 1)); }
ok() { echo "ok:   $*"; }

# scenario setup: active state clients scan upok profiles...
setup() {
    local active=$1 state=$2 clients=$3 scan=$4 upok=$5 grace=${6:-0}
    rm -f "$STATE"/* "$NMDIR"/*
    echo "$active" > "$STATE/active"; echo "$state" > "$STATE/state"
    echo "$clients" > "$STATE/clients"; printf '%b' "$scan" > "$STATE/scan"
    printf '%b' "$upok" > "$STATE/upok"; : > "$STATE/calls.log"
    printf '%s\n' "802-11-wireless|HomeNet|infrastructure|Home WiFi|no" \
                  "802-11-wireless|Casa: 5G|infrastructure|Casa5G|no" > "$STATE/profiles"
    write_conf "$grace"
}
run() {
    PATH="$BIN:$PATH" STATE_DIR="$STATE" NM_DIR="$NMDIR" \
    AUTOHOTSPOT_CONF="$TEST_ROOT/ap.conf" AUTOHOTSPOT_NM_CONNECTIONS_DIR="$NMDIR" \
        bash "$SCRIPT" "$@" > "$TEST_ROOT/out.log" 2>&1
}
called() { grep -qF -- "$1" "$STATE/calls.log"; }
expect() { # description, command...
    local d=$1; shift
    if "$@"; then ok "$d"; else fail "$d"; sed 's/^/      /' "$TEST_ROOT/out.log" "$STATE/calls.log"; fi
}
not() { ! "$@"; }

# 1 connected to a known network: nothing happens
setup "HomeNet" 100 0 "Home WiFi\n" "HomeNet\n"
run; expect "connected: no hotspot" not called "connection up"

# 2 no connection, known WiFi out of range: hotspot with the settings from the conf file
setup "--" 30 0 "Other\n" "HomeNet\n"
run
expect "out of range: hotspot started" called "connection up Hotspot_Test"
expect "hotspot profile mode 600" test "$(stat -c %a "$NMDIR/Hotspot_Test.nmconnection")" = 600
expect "profile has shared ipv4" grep -qx "method=shared" "$NMDIR/Hotspot_Test.nmconnection"
expect "profile has static ip" grep -qx "address1=10.0.0.1/24" "$NMDIR/Hotspot_Test.nmconnection"
expect "profile is WPA2 psk" grep -qx "key-mgmt=wpa-psk" "$NMDIR/Hotspot_Test.nmconnection"
expect "profile has the password" grep -qxF -- "psk=$PASSWORD" "$NMDIR/Hotspot_Test.nmconnection"
expect "profile does not autoconnect" grep -qx "autoconnect=false" "$NMDIR/Hotspot_Test.nmconnection"
expect "password never on a command line" not grep -qF -- 's3cret' "$STATE/calls.log"
expect "script has no password" not grep -qF -- 's3cret' "$SCRIPT"

# 3 no connection, known WiFi in range: reconnect to it, no hotspot
setup "--" 30 0 "Home WiFi\n" "HomeNet\n"
run
expect "in range: known network used" called "connection up HomeNet"
expect "in range: no hotspot" not called "connection up Hotspot_Test"

# 3b profile name with a colon and matching ssid
setup "--" 30 0 "Casa5G\n" "Casa: 5G\n"
run; expect "name with colon handled" called "connection up Casa: 5G"

# 4 known WiFi visible but connecting fails: fall back to the hotspot
setup "--" 30 0 "Home WiFi\n" ""
run
expect "failed connect: tried home" called "connection up HomeNet"
expect "failed connect: hotspot started" called "connection up Hotspot_Test"

# 5 hotspot up, client connected, known WiFi in range: hotspot stays
setup "Hotspot_Test" 100 1 "Home WiFi\n" "HomeNet\n"
run
expect "client connected: hotspot not taken down" not called "connection down"
expect "client connected: no scan-triggered switch" not called "connection up HomeNet"

# 6 hotspot up, no client, known WiFi in range: switch back to home
setup "Hotspot_Test" 100 0 "Home WiFi\n" "HomeNet\n"
run
expect "no client: hotspot down" called "connection down Hotspot_Test"
expect "no client: home up" called "connection up HomeNet"

# 7 hotspot up, no client, nothing known in range: stays
setup "Hotspot_Test" 100 0 "Other\n" "HomeNet\n"
run; expect "nothing in range: hotspot stays" not called "connection down"

# 8 hotspot up, home visible but connect fails: hotspot is restored
setup "Hotspot_Test" 100 0 "Home WiFi\n" ""
run
expect "failed switch: hotspot restored" test "$(cat "$STATE/active")" = "Hotspot_Test"

# 9 grace period: NetworkManager connects on its own while we wait
setup "--" 30 0 "Other\n" "" 6
echo "HomeNet" > "$STATE/connect_on_sleep"
run
expect "grace: autoconnect wins, no hotspot" not called "connection up Hotspot_Test"

# 10 grace expired: hotspot
setup "--" 30 0 "Other\n" "" 6
run; expect "grace expired: hotspot started" called "connection up Hotspot_Test"

# 11 force, regenerate
setup "HomeNet" 100 0 "Home WiFi\n" "HomeNet\n"
run -a
expect "-a: hotspot forced" called "connection up Hotspot_Test"
expect "-a: timer stopped" called "systemctl stop autohotspot.timer"
setup "HomeNet" 100 0 "Home WiFi\n" "HomeNet\n"
run -r
expect "-r: profile written" test -f "$NMDIR/Hotspot_Test.nmconnection"
expect "-r: no connection changed" not called "connection up"

# ---------------------------------------------------------------- installer routine
(
    set +u  # the installer does not run with nounset
    export INSTALLATION_PATH="$ROOT"
    SYSTEMD_PATH="$TEST_ROOT/systemd"; mkdir -p "$SYSTEMD_PATH"
    export CI_RUNNING=false INSTALLATION_LOGFILE="$TEST_ROOT/install.log"
    source "$ROOT/installation/includes/02_helpers.sh"
    source "$ROOT/installation/includes/01_default_config.sh"
    source "$ROOT/installation/routines/setup_autohotspot.sh"
    source "$ROOT/installation/routines/setup_autohotspot_NetworkManager.sh"
    AUTOHOTSPOT_INTERFACES_CONF_FILE="$TEST_ROOT/interfaces"
    AUTOHOTSPOT_TARGET_PATH="$TEST_ROOT/usr_bin_autohotspot"
    AUTOHOTSPOT_CONF_FILE="$TEST_ROOT/etc_autohotspot.conf"
    AUTOHOTSPOT_SERVICE_PATH="$SYSTEMD_PATH/autohotspot.service"
    AUTOHOTSPOT_TIMER_PATH="$SYSTEMD_PATH/autohotspot.timer"
    AUTOHOTSPOT_DNSMASQ_DIR="$TEST_ROOT/dnsmasq"
    AUTOHOTSPOT_NETWORKMANAGER_CONNECTIONS_PATH="$TEST_ROOT/nmsys"; mkdir -p "$AUTOHOTSPOT_NETWORKMANAGER_CONNECTIONS_PATH"
    ENABLE_AUTOHOTSPOT=true; WIFI_INTERFACE=wlan0; AUTOHOTSPOT_PASSWORD="$PASSWORD"
    sudo() { if [[ "$1" == install ]]; then shift; command install -m 600 "${@:5}"; else "$@"; fi; }
    systemctl() { return 0; }
    nmcli() { return 0; }
    raspi-config() { return 0; }
    verify_apt_packages() { :; }
    verify_service_enablement() { :; }
    verify_files_chmod_chown() { [[ "$(stat -c %a "${@:4}")" == "$1" ]]; }
    log() { echo -e "$1"; }
    print_lc() { echo -e "$1"; }
    exit_on_error() { echo "installer error: $*"; exit 1; }
    _get_interface() { :; }
    _run_setup_autohotspot_NetworkManager >"$TEST_ROOT/inst.out" 2>&1 || { echo "installer routine failed"; exit 1; }
    # the written settings file must round-trip the awkward password
    ( source "$AUTOHOTSPOT_CONF_FILE"; [[ "$AP_PASSWORD" == "$PASSWORD" && "$AP_SSID" == "$AUTOHOTSPOT_SSID" ]] ) || { echo "conf round trip failed"; exit 1; }
    [[ "$(stat -c %a "$AUTOHOTSPOT_CONF_FILE")" == 600 ]] || { echo "conf mode"; exit 1; }
    ! grep -qF 's3cret' "$AUTOHOTSPOT_TARGET_PATH" "$AUTOHOTSPOT_SERVICE_PATH" "$AUTOHOTSPOT_TIMER_PATH" || { echo "password leaked"; exit 1; }
    grep -qx 'Type=oneshot' "$AUTOHOTSPOT_SERVICE_PATH" || { echo "service type"; exit 1; }
    # no password given: refuse to install
    AUTOHOTSPOT_PASSWORD=""
    out=$(setup_autohotspot 2>&1) && { echo "empty password was accepted"; exit 1; }
    exit 0
)
rc=$?
if [[ $rc -eq 0 ]]; then ok "installer routine (conf 600, no secret in script, empty password refused)"; else fail "installer routine"; fi

# no default password anywhere in the repository
if grep -rn "PlayItLoud" "$ROOT/installation" "$ROOT/resources/autohotspot" "$ROOT/documentation" >/dev/null 2>&1; then
    fail "default hotspot password still present in the repository"
else
    ok "no default hotspot password in the repository"
fi

echo
if [[ $fails -ne 0 ]]; then echo "$fails check(s) failed"; exit 1; fi
echo "all autohotspot checks passed"
