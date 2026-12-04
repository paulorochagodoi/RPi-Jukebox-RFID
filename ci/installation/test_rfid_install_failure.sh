#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
TEST_ROOT=$(mktemp -d)
trap 'rm -rf "$TEST_ROOT"' EXIT
mkdir -p "$TEST_ROOT/project/installation/components"
sed '/^### SETUP LOGGING/,$d' "$ROOT/installation/install-jukebox.sh" > "$TEST_ROOT/installer-functions.sh"
cat > "$TEST_ROOT/project/installation/components/setup_rfid_reader.sh" <<'SCRIPT'
#!/usr/bin/env bash
echo "reader setup stdout"
echo "reader setup diagnostic" >&2
exit "$READER_STATUS"
SCRIPT
chmod +x "$TEST_ROOT/project/installation/components/setup_rfid_reader.sh"
cat > "$TEST_ROOT/run.sh" <<'SCRIPT'
#!/usr/bin/env bash
source "$TEST_ROOT/installer-functions.sh"
source "$ROOT/installation/includes/02_helpers.sh"
source "$ROOT/installation/routines/setup_rfid_reader.sh"
source "$ROOT/installation/routines/install.sh"
INSTALLATION_PATH="$TEST_ROOT/project"
INSTALLATION_LOGFILE="$TEST_ROOT/log"
_setup_logging
sudo() { [[ "${FAIL_CHMOD:-false}" != true ]]; }
tee() {
    if [[ "${FAIL_TEE:-false}" == true ]]; then
        local output
        output=$(cat)
        printf '%s\n' "$output" | command tee "$@"
        [[ "$output" != *'reader setup stdout'* ]] || return 38
    else
        command tee "$@"
    fi
}
clear_c() { :; }
customize_options() { :; }
show_slow_hardware_message() { :; }
prepare_dependencies() { :; }
set_raspi_config() { :; }
init_git_repo_from_tardir() { :; }
setup_jukebox_core() { :; }
setup_mpd() { :; }
setup_samba() { :; }
setup_jukebox_webapp() { :; }
setup_kiosk_mode() { :; }
optimize_boot_time() { echo next-stage >> "$TEST_ROOT/stages"; }
setup_autohotspot() { :; }
setup_postinstall() { :; }
cleanup() { :; }
finish() { echo finish >> "$TEST_ROOT/stages"; }
run_with_timer install
finish
SCRIPT
export ROOT TEST_ROOT
run_case() {
    local enabled=$1 status=$2 expected=$3 ci=${4:-false} failure=${5:-none}
    : > "$TEST_ROOT/stages"
    : > "$TEST_ROOT/log"
    local actual=0
    CI_RUNNING="$ci" ENABLE_RFID_READER="$enabled" READER_STATUS="$status" \
        FAIL_CHMOD="$([[ "$failure" == chmod ]] && echo true || echo false)" \
        FAIL_TEE="$([[ "$failure" == tee ]] && echo true || echo false)" \
        bash "$TEST_ROOT/run.sh" | cat > "$TEST_ROOT/console" || actual=$?
    if [[ "$ci" == true ]]; then
        cp "$TEST_ROOT/console" "$TEST_ROOT/log"
    fi
    if [[ "$expected" == fail ]]; then
        [[ "$actual" -ne 0 ]] || { echo 'RFID failure returned success' >&2; exit 1; }
        if grep -q 'next-stage\|finish' "$TEST_ROOT/stages"; then
            echo 'Installer continued after RFID failure' >&2
            exit 1
        fi
        case "$failure" in
            chmod) message='Failed to prepare the RFID reader setup script' ;;
            tee) message='Failed to display RFID reader setup output' ;;
            *) message='RFID.*37' ;;
        esac
        grep -q "$message" "$TEST_ROOT/console"
        grep -q "$message" "$TEST_ROOT/log"
        if [[ "$failure" != chmod ]]; then
            grep -q 'reader setup diagnostic' "$TEST_ROOT/console"
            grep -q 'reader setup diagnostic' "$TEST_ROOT/log"
        fi
    else
        [[ "$actual" -eq 0 ]]
        grep -q next-stage "$TEST_ROOT/stages"
        grep -q finish "$TEST_ROOT/stages"
        if [[ "$enabled" == false ]]; then
            if grep -q 'reader setup' "$TEST_ROOT/log"; then
                echo 'RFID setup ran when disabled' >&2
                exit 1
            fi
        else
            grep -q 'reader setup stdout' "$TEST_ROOT/console"
            grep -q 'reader setup stdout' "$TEST_ROOT/log"
        fi
    fi
}
run_case true 37 fail
run_case true 0 success
run_case false 37 success
run_case true 37 fail true
run_case true 0 success true
run_case true 0 fail false chmod
run_case true 0 fail false tee
echo 'RFID installer propagation tests passed'
