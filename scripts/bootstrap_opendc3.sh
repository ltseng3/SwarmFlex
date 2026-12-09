#!/usr/bin/env bash
set -euo pipefail
# Provide the user-uploaded OpenDC3 source ZIP as first positional argument.
# This operation requires network access for Gradle 8.14.4 and Maven dependencies.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ZIP="${1:?usage: bash scripts/bootstrap_opendc3.sh /path/to/opendc-master.zip}"
VENDOR="$ROOT/vendor/opendc3"
mkdir -p "$VENDOR"
python - "$ZIP" "$VENDOR" <<'PY'
import sys,zipfile,pathlib,shutil
p=pathlib.Path(sys.argv[1]);target=pathlib.Path(sys.argv[2]);n=0
with zipfile.ZipFile(p) as z:
 for info in z.infolist():
  if info.is_dir() or not info.filename.startswith('opendc-master/'):continue
  components=pathlib.PurePosixPath(info.filename).parts
  if '..' in components:raise RuntimeError('unsafe archive path')
  dest=target.joinpath(*components[1:]);dest.parent.mkdir(parents=True,exist_ok=True)
  with z.open(info) as src,dest.open('wb') as out:shutil.copyfileobj(src,out)
  n+=1
print('Extracted OpenDC source files:',n)
PY
cd "$VENDOR"
sh gradlew :opendc-cli:distTar --no-daemon
mkdir -p opendc-cli/build/distributions
# Unpack built CLI under the path expected by the integration harness.
tar -xf opendc-cli/build/distributions/OpenDCExperimentRunner.tar -C opendc-cli/build/distributions
"$VENDOR/opendc-cli/build/distributions/OpenDCExperimentRunner/bin/opendc" --help
