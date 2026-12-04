#!/usr/bin/env bash

_run_setup_rfid_reader() {
    local script="${INSTALLATION_PATH}"/installation/components/setup_rfid_reader.sh
    sudo chmod +x "$script" || exit_on_error "Failed to prepare the RFID reader setup script."
    "$script" 2>&1 | tee /dev/fd/3
    local pipeline_status=("${PIPESTATUS[@]}")
    if [ "${pipeline_status[0]}" -ne 0 ]; then
        exit_on_error "RFID reader configuration failed (exit code ${pipeline_status[0]})."
    fi
    if [ "${pipeline_status[1]}" -ne 0 ]; then
        exit_on_error "Failed to display RFID reader setup output."
    fi
}

setup_rfid_reader() {
    if [ "$ENABLE_RFID_READER" == true ] ; then
        run_with_log_frame _run_setup_rfid_reader "Install RFID Reader"
    fi
}
