#!/bin/bash
# Stage the official macOS helper before running package.sh. Never modify the original download.
set -euo pipefail
cd "$(dirname "$0")/../.."
version="2026.12.12"
checksum="1f5896e8d8f6a29c97ce1b9831923284cbe852d086a52b9d7286065e5bbed619"
helper="${1:-$HOME/Downloads/yt-dlp_macos}"
if [ ! -f "$helper" ]; then
    echo "Download https://github.com/yt-dlp/yt-dlp/releases/download/$version/yt-dlp_macos and pass its path to this script." >&2
    exit 1
fi
actual="$(shasum -a 256 < "$helper" | cut -d ' ' -f 1)"
if [ "$actual" != "$checksum" ]; then
    echo "yt-dlp checksum mismatch. Expected the official $version macOS build." >&2
    exit 1
fi
mkdir -p backend/bin
install -m 755 "$helper" backend/bin/yt-dlp
echo "Staged yt-dlp $version."
