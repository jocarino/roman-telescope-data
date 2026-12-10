"""Fetch data/planets.json from the GitHub Release named in data/RELEASE.

The data file is too big to commit (a 6k-planet build is ~90 MB), so the repo is
code-only: each pipeline run's planets.json is uploaded as a release asset
(scripts/release-data.sh) and the deploy build downloads it here.

No-op when data/planets.json already exists (local checkouts have the real file on
disk), unless that file was stamped by a different release than data/RELEASE names: then it
is a stale copy of published data and is replaced. An unstamped local build is never touched;
a file that does not parse at all (a truncated download) is re-fetched.

Worktrees usually symlink data/planets.json to the main checkout's file. A re-fetch never
writes through that link -- an older worktree pinning an older release would otherwise
overwrite main's (and every other worktree's) catalogue. The link is replaced by a regular
file in this checkout instead, and the shared file is left alone.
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


_CORRUPT = object()  # sentinel: the local file exists but is not a readable planets.json


def _local_release_tag() -> str | None | object:
    """The release stamped into the local file; None for an unstamped local build, or
    `_CORRUPT` when the file cannot be read as JSON at all (which must not pass for a build)."""
    try:
        doc = json.loads(DATA.read_text())
    except (OSError, ValueError):
        return _CORRUPT
    if not isinstance(doc, dict):
        return _CORRUPT
    prov = doc.get("provenance")
    return prov.get("release_tag") if isinstance(prov, dict) else None


def main() -> None:
    if not RELEASE_FILE.exists():
        if DATA.exists():
            return
        sys.exit(f"{RELEASE_FILE} missing: no data release tag to fetch from.")
    tag = RELEASE_FILE.read_text().strip()
    if DATA.exists():
        local = _local_release_tag()
        if local is _CORRUPT:
            print(f"{DATA} is not readable JSON (truncated or corrupt); re-fetching {tag}.")
        elif local in (None, tag):
            print(f"{DATA} already present ({DATA.stat().st_size / 1e6:.1f} MB, "
                  f"release {local or 'unpublished local build'}); nothing to fetch.")
            return
        else:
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
    # Write beside DATA itself, never at a symlink's target: os.replace swaps the LINK for a
    # regular file, so a worktree's shared link to main's catalogue is detached, not overwritten.
    linked = DATA.is_symlink()
    tmp = DATA.with_name(f".{DATA.name}.tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, DATA)
    print(f"Fetched {DATA} from release {tag} ({len(blob) / 1e6:.1f} MB).")
    if linked:
        print(f"  {DATA} was a symlink to a shared file; it is now a local copy for this "
              "checkout, and the shared file was left untouched.")


if __name__ == "__main__":
    main()
