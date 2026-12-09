#!/usr/bin/env bash
# Run on a developer machine with GitHub access, Python, Java 21, and (for full
# OpenDT services) Docker. This script is intentionally not run in offline CI.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="${ROOT}/vendor/opendt-upstream"
PIN="21da08cc20fdbc391780b0800bf83fdfb2695e90"
if [ ! -d "${REPO}/.git" ]; then
  mkdir -p "${ROOT}/vendor"
  git clone https://github.com/atlarge-research/opendt.git "${REPO}"
fi
git -C "${REPO}" fetch origin master
git -C "${REPO}" checkout --detach "${PIN}"
python -m pip install -e "${REPO}/libs/common" pandas
python -m pip install -e "${ROOT}[opendt]"
RUNNER="${REPO}/opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner"
if [ ! -f "$RUNNER" ]; then
  echo "Missing the pinned OpenDC runner: $RUNNER" >&2
  exit 2
fi
chmod +x "$RUNNER"
echo "OpenDT upstream pinned at $PIN"
echo "Native OpenDC runner available: $RUNNER"
echo "For full OpenDT REST API: cd ${REPO} && make up"
