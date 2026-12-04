# Jukebox Installation Routines

## Logging - Bash Script output rules

```bash
run_and_print_lc "Run a command and log its output to both console and logfile"
print_lc         "This message will be logged to both console and logfile"
print_c          "This message will only be logged to the console"
log              "This message will only be logged to the logfile"
clear_c          "Clears the console screen"
```

[Learn more about bash script outputs](https://stackoverflow.com/questions/18460186/writing-outputs-to-log-file-and-console)

## Installation

[Install Phoniebox software](../documentation/builders/installation.md#install-phoniebox-software)

## Local Web App bundle

A local bundle can be produced from a clean checkout of the exact commit used for the backend.
The producer needs Node.js 22.12 or newer in the 22.x series, npm and Python 3.9 or newer.
It runs `npm ci` against `src/webapp/package-lock.json` and then `npm run build`.

```bash
git -C /path/to/clean-checkout rev-parse HEAD
python3 /path/to/clean-checkout/installation/webapp_local_bundle.py create \
  --source /path/to/clean-checkout --output /path/outside/checkout/webapp.tar.gz
```

Keep `webapp.tar.gz` and `webapp.tar.gz.sha256` together. The archive contains a manifest with the
full source commit and checksums for each build file. The checksum file detects accidental changes
but must be obtained from a trusted source along with the bundle.

Select the local bundle by exporting its absolute path when launching the installer:

```bash
export WEBAPP_LOCAL_BUNDLE=/path/to/webapp.tar.gz
```

The setup compares the manifest commit to the installed backend checkout's full `HEAD`, validates
both checksum layers and rejects unsupported archive paths before installing into `src/webapp/build`.
A missing or invalid bundle stops setup and does not fall back to a release download. The build
destination must not already exist. Confirm the producer's printed SHA matches the desired backend
SHA before installation; a branch moving later does not change the bundle's recorded commit. The
installer must itself come from a commit containing the local bundle implementation.
