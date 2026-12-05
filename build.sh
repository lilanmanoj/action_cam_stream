#!/usr/bin/env bash
# Build the standalone CamViewer executable (single file, no Python needed to run it).
# Output: ./CamViewer   (ffmpeg must still be installed on the system)
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet pyinstaller PyQt5

.venv/bin/pyinstaller --noconfirm --clean --onefile --windowed \
    --name CamViewer \
    --workpath build --distpath dist --specpath build \
    camviewer.py

cp dist/CamViewer ./CamViewer
chmod +x ./CamViewer
rm -rf build dist
echo "Built $(pwd)/CamViewer"
