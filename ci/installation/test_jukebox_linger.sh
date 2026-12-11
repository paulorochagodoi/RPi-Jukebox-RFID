#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT
cat > "$TMP_DIR/run.sh" <<'SCRIPT'
#!/usr/bin/env bash
source "$ROOT/installation/routines/setup_jukebox_core.sh"
CURRENT_USER='fixture user'
SYSTEMD_USR_PATH='/fixture/systemd'
JUKEBOX_SERVICE_NAME="$SYSTEMD_USR_PATH/jukebox-daemon.service"
INSTALLATION_PATH='/fixture/project'
print_lc() { echo "$*"; }
exit_on_error() { echo "$*" >&2; exit 1; }
sudo() {
    printf 'sudo' >> "$TMP_DIR/calls"
    printf ' <%s>' "$@" >> "$TMP_DIR/calls"
    echo >> "$TMP_DIR/calls"
    if [[ "$1" == loginctl && "$FAIL_LINGER" == true ]]; then return 42; fi
}
systemctl() { printf 'systemctl %s\n' "$*" >> "$TMP_DIR/calls"; }
_jukebox_core_register_as_service
SCRIPT
export ROOT TMP_DIR
FAIL_LINGER=false bash "$TMP_DIR/run.sh"
grep -Fxq 'sudo <loginctl> <enable-linger> <fixture user>' "$TMP_DIR/calls"
grep -Fxq 'systemctl --user enable jukebox-daemon.service' "$TMP_DIR/calls"
: > "$TMP_DIR/calls"
if FAIL_LINGER=true bash "$TMP_DIR/run.sh" > "$TMP_DIR/output" 2>&1; then
    echo 'Failed linger was accepted' >&2; exit 1
fi
if grep -q '^systemctl' "$TMP_DIR/calls"; then
    echo 'Service setup continued after linger failure' >&2; exit 1
fi
grep -q 'Failed to enable linger for fixture user' "$TMP_DIR/output"
: > "$TMP_DIR/calls"
CI_RUNNING=true FAIL_LINGER=true bash "$TMP_DIR/run.sh" > "$TMP_DIR/output" 2>&1
if grep -q 'loginctl' "$TMP_DIR/calls"; then
    echo 'CI should not call loginctl' >&2; exit 1
fi
grep -Fxq 'systemctl --user enable jukebox-daemon.service' "$TMP_DIR/calls"
grep -q 'Skipping linger in CI' "$TMP_DIR/output"
echo 'Linger setup tests passed'
