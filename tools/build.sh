#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
workspace_dir=${ZEPHYR_WORKSPACE:-"$HOME/Zephyr"}

export ZEPHYR_BASE="$workspace_dir/zephyr"
export PATH="$workspace_dir/.venv/bin:$PATH"
export PYTHONPYCACHEPREFIX="$project_dir/.cache/python"
export CCACHE_DIR="$project_dir/.cache/ccache"
export XDG_CACHE_HOME="$project_dir/.cache"

mkdir -p "$XDG_CACHE_HOME"

cd "$workspace_dir"
if [ ! -f "$project_dir/local/signing.pem" ]; then
    mkdir -p "$project_dir/local"
    (umask 077; "$workspace_dir/.venv/bin/python" \
        "$workspace_dir/bootloader/mcuboot/scripts/imgtool.py" keygen \
        -k "$project_dir/local/signing.pem" -t ecdsa-p256)
fi

exec "$workspace_dir/.venv/bin/west" build --sysbuild \
    -b rpi_pico2/rp2350a/m33_0/w \
    -d "$project_dir/build/ota" \
    "$project_dir/firmware" -- \
    -DUSER_CACHE_DIR="$project_dir/.cache/zephyr" \
    "-DSB_CONFIG_BOOT_SIGNATURE_KEY_FILE=\"$project_dir/local/signing.pem\"" "$@"
