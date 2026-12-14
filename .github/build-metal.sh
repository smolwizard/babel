#!/bin/bash
# Builds babel-metal (app/metal) for Apple silicon on a GitHub Mac, Apple silicon or Intel
# (.github/workflows/metal-engine.yml), and packs it with its kernels into
# ${RUNNER_TEMP}/babel-metal.tar.gz for the release (.github/build-release.sh, BABEL_METAL_DIR).
# Written for macOS's bash 3.2.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_TAR="${RUNNER_TEMP:-/tmp}/babel-metal.tar.gz"
cd "${ROOT}/app/metal"

pinned="$(grep -o 'revision: "[0-9a-f]*"' Package.swift | cut -d'"' -f2)"
[[ -n "${pinned}" && "${pinned}" == "$(cat REVISION)" ]] \
  || { echo "Package.swift and REVISION pin different cohere-metal commits"; exit 1; }

# The newest Xcode on the machine; Metal 4 needs Xcode 26 or later.
x="$(ls -d /Applications/Xcode_*.app 2>/dev/null | sort -V | tail -n 1 || true)"
[[ -n "${x}" ]] && sudo xcode-select -s "${x}/Contents/Developer"
xcodebuild -version
swift --version
major="$(xcodebuild -version | sed -n 's/^Xcode \([0-9]*\).*/\1/p' | head -n 1)"
[[ "${major:-0}" -ge 26 ]] || { echo "This Mac's newest Xcode is ${major:-unknown}; babel-metal needs Xcode 26 or later."; exit 1; }

swift build -c release --arch arm64 --product babel-metal
bin="$(swift build -c release --arch arm64 --show-bin-path)"
rm -rf out
mkdir -p out
cp "${bin}/babel-metal" out/
cp -R "${bin}/cohere-metal_CohereMetal.bundle" out/
file out/babel-metal
file out/babel-metal | grep -q arm64 || { echo "babel-metal isn't an Apple silicon program"; exit 1; }
[[ -n "$(find out/cohere-metal_CohereMetal.bundle -name Kernels.metal)" ]] || { echo "the kernels are missing"; exit 1; }

# On Apple silicon it must start and answer without a model: it says the model is missing (or the
# macOS is too old, or the machine has no GPU). An Intel Mac can't start it.
if [[ "$(uname -m)" == "arm64" ]]; then
  reply="$(./out/babel-metal "${RUNNER_TEMP:-/tmp}/no-model" < /dev/null || true)"
  echo "${reply}"
  [[ "${reply}" == *'"error"'* ]] || { echo "babel-metal didn't answer"; exit 1; }
else
  echo "Built on an Intel Mac: babel-metal wasn't started here."
fi

tar -czf "${OUT_TAR}" -C out .
ls -l "${OUT_TAR}"
