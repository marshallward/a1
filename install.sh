#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
prefix="$HOME/.local"
app="$prefix/share/a1"
mkdir -p "$app" "$prefix/bin" "$prefix/share/bash-completion/completions"

if [[ ! -x "$app/venv/bin/python" ]]; then
    python3 -m venv "$app/venv"
fi
"$app/venv/bin/python" -m pip install --disable-pip-version-check -r requirements.txt

# Reuse the extracted OrcaSlicer runtime across source updates.
if [[ ! -x "$app/squashfs-root/AppRun" ]]; then
    tmp=$(mktemp -d "$app/.orca.XXXXXXXX")
    trap 'rm -rf -- "$tmp"' EXIT
    (
        cd "$tmp"
        curl -fLSs -o orca.AppImage \
            https://github.com/OrcaSlicer/OrcaSlicer/releases/download/v2.5.5/OrcaSlicer_Linux_AppImage_Ubuntu2404_V2.5.5.AppImage
        sha256sum -c <<< '9b54233d2d9bea7f670a5a80db4b4c27c8368e9f07950832caf476ea811586d6  orca.AppImage'
        chmod +x orca.AppImage
        ./orca.AppImage --appimage-extract >/dev/null
        mv -T squashfs-root "$app/squashfs-root"
    )
fi

install -m644 cli.py slice.py profiles/*.json "$app/"
install -m644 completions/a1 "$prefix/share/bash-completion/completions/a1"
install -m755 a1 "$prefix/bin/a1"
"$prefix/bin/a1" --help >/dev/null
echo "Installed $prefix/bin/a1"
