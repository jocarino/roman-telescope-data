"""Fetch data/planets.json from the GitHub Release named in data/RELEASE.

The data file is too big to commit (a 6k-planet build is ~90 MB), so the repo is
code-only: each pipeline run's planets.json is uploaded as a release asset
(scripts/release-data.sh) and the deploy build downloads it here.

No-op when data/planets.json already exists (local checkouts have the real file on
disk), unless that file was stamped by a different release than data/RELEASE names: then it
is a stale copy of published data and is replaced. An unstamped local build is never touched.
Public repos download via the browser URL; set GH_TOKEN for private repos
(the script then goes through the API asset endpoint). Stdlib only — runs in the
slim Docker build stage with no extra dependencies.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

REPO = os.environ.get("GH_REPO", "jocarino/roman-telescope-data")
DATA = Path("data/planets.json")
RELEASE_FILE = Path("data/RELEASE")


def _get(url: str, token: str | None, accept: str) -> bytes:
    req = urllib.request.Request(url, headers={"Accept": accept})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 (github.com)
        return resp.read()


def _local_release_tag() -> str | None:
    try:
        return (json.loads(DATA.read_text()).get("provenance") or {}).get("release_tag")
    except (OSError, ValueError, AttributeError):
        return None


def main() -> None:
    if not RELEASE_FILE.exists():
        if DATA.exists():
            return
        sys.exit(f"{RELEASE_FILE} missing: no data release tag to fetch from.")
    tag = RELEASE_FILE.read_text().strip()
    if DATA.exists():
        local = _local_release_tag()
        if local in (None, tag):
            print(f"{DATA} already present ({DATA.stat().st_size / 1e6:.1f} MB, "
                  f"release {local or 'unpublished local build'}); nothing to fetch.")
            return
        print(f"{DATA} is from release {local}, but {RELEASE_FILE} pins {tag}; re-fetching.")
    token = os.environ.get("GH_TOKEN") or None

    if token:
        # Private repo: resolve the asset id via the API, then download it.
        meta = json.loads(_get(
            f"https://api.github.com/repos/{REPO}/releases/tags/{tag}",
            token, "application/vnd.github+json",
        ))
        asset = next(a for a in meta["assets"] if a["name"] == DATA.name)
        blob = _get(asset["url"], token, "application/octet-stream")
    else:
        blob = _get(
            f"https://github.com/{REPO}/releases/download/{tag}/{DATA.name}",
            None, "application/octet-stream",
        )

    DATA.parent.mkdir(parents=True, exist_ok=True)
    target = Path(os.path.realpath(DATA))  # a symlinked data file is replaced at its target
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, target)
    print(f"Fetched {DATA} from release {tag} ({len(blob) / 1e6:.1f} MB).")


if __name__ == "__main__":
    main()
