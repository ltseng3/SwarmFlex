# Original research evidence

The original `swarmflex-research.zip` is the immutable research handoff.
SHA-256: `163a866c38704714802b759f71bf0e8ecdc3826bb47d3ba3ba62e1a91eb97e0f`.

This repository retains original synthetic CSV/JSON inputs needed by the
coordination study tests, plus a terminal-task fixture extracted from the raw
archived OpenDC Parquet. It does not redistribute historical wheel files,
embedded Git history, presentation materials, local journals, upstream source
snapshots, or the complete historical evidence archive. The original ZIP
contains the full raw Parquet, benchmark results, checksums, native SWARM patch
and presentations. Historical verification scripts and documents refer to that
original layout and should be run there. Never overwrite preserved fixtures;
put fresh experiment output in `runs/`. The old `STUDY_SHA256.json` was not
copied because it describes a different version of the code.
