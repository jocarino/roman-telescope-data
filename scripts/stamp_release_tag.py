#!/usr/bin/env python3
"""Write the release tag into `planets.json`'s provenance header, so the published file
knows its own name.

The tag is chosen at publish time, after the build has already run, so the pipeline cannot
know it. Without this step `provenance.release_tag` stays null and a downloaded file can be
matched to its release only by whoever still has the URL it came from.

scripts/release-data.sh stamps a staged copy (OUT) for upload and stamps the real file only
after the release exists, so a failed release never leaves a tag that does not exist. Writes
are atomic (temp file + rename): an interrupted stamp cannot truncate the only local copy.

Usage:  python3 scripts/stamp_release_tag.py data/planets.json data-20260805-1200 [OUT]
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def stamp(path: Path, tag: str, out: Path | None = None) -> None:
    doc = json.loads(path.read_text())
    prov = doc.get("provenance")
    if not isinstance(prov, dict):
        raise SystemExit(
            f"{path} has no provenance header — it was built by a pipeline older than "
            "2026-08-05. Rebuild before releasing, or the published file will not say what "
            "it was built from."
        )
    prov["release_tag"] = tag
    # realpath: replace the target of a symlinked data file, not the link itself.
    target = Path(os.path.realpath(out or path))
    tmp = target.with_name(f".{target.name}.tmp")
    # indent=2 to match pipeline/emit/writer.py, so re-stamping is a one-line diff.
    tmp.write_text(json.dumps(doc, indent=2))
    os.replace(tmp, target)


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print(__doc__, file=sys.stderr)
        return 2
    out = Path(argv[3]) if len(argv) == 4 else None
    stamp(Path(argv[1]), argv[2], out)
    print(f"Stamped release_tag={argv[2]} into {out or argv[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
