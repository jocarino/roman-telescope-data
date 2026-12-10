"""Pipeline CLI.

Milestone 1:
    uv run python -m pipeline build            # build demo planets, print colours, write JSON
    uv run python -m pipeline build --limit 1  # just the first
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from pipeline import provenance
from pipeline.catalog import CURATED_NAMES, _slug, catalog_bulk, catalog_planets
from pipeline.config import INSTRUMENTS, ROMAN_CGI
from pipeline.demo_planets import demo_planets
from pipeline.drift import fingerprint_rows
from pipeline.emit.cache import cached_build_record
from pipeline.emit.writer import DEFAULT_OUT, write_planets
from pipeline.fetch.archive import _adql_bulk
from pipeline.models import PlanetsFile
from pipeline.solar_system import solar_system_planets
from pipeline.system import attach_systems


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def cmd_build(args: argparse.Namespace) -> None:
    generated_at = _now_iso()
    archive_snapshot = None
    archive_rows = []
    instruments = [ROMAN_CGI] if args.targets_only is False else list(INSTRUMENTS.values())
    if args.source == "demo":
        inputs = demo_planets()
    elif args.planet:
        # The one-planet fast path. A dated release is always behind the Archive, so the
        # commonest newsjackable story ("new planet discovered") is the one we cannot answer
        # from data/planets.json. This pulls that single row live and builds it in seconds.
        # It writes to --out, never over the release file, so nothing else is disturbed.
        inputs, archive_rows = catalog_planets(list(args.planet), use_cache=not args.no_cache)
        if not inputs:
            print(
                f"\nNo colour for {', '.join(args.planet)}: the completeness gate rejected it "
                f"(reason above).\nThat is still a post — 'we can't compute a colour for this "
                f"one yet, and here is exactly\nwhich number is missing' beats a guess."
            )
            return
    elif args.bulk is not None:
        catalog, archive_rows = catalog_bulk(args.bulk, use_cache=not args.no_cache)
        inputs = solar_system_planets() + catalog
        archive_snapshot = asdict(fingerprint_rows([asdict(row) for row in archive_rows]))
        # The drift probe has no row limit; a build cut off at --bulk N is not the full set and
        # would look like "+k planets" forever, so it must not become a release baseline.
        if any(q.adql == _adql_bulk(args.bulk) and q.rows >= args.bulk
               for q in provenance.recorded_queries()):
            print(f"\nWARNING: the Archive returned the full --bulk {args.bulk} rows, so this "
                  "build may be missing planets. No drift snapshot written; raise --bulk to "
                  "release it.")
            archive_snapshot = None
    else:
        catalog, archive_rows = catalog_planets(use_cache=not args.no_cache)
        inputs = solar_system_planets() + catalog
    if args.limit is not None:
        inputs = inputs[: args.limit]
        archive_snapshot = None

    records = []
    hits = 0
    for pin in inputs:
        rec, was_hit = cached_build_record(
            pin, instruments, generated_at, use_cache=not args.no_cache
        )
        hits += was_hit
        records.append(rec)
        tc = rec.true_colour
        roman = rec.instrument_views[0]
        print(f"\n{rec.name}  [{rec.provenance}]")
        print(f"  true colour : {tc.hex}  lumY={tc.luminance_y:.3f}  oog={tc.out_of_gamut}")
        print(
            f"  roman view  : {roman.colour.hex}  "
            f"dE2000={roman.reconstruction_error.delta_e2000:.1f}  "
            f"(source={roman.band_samples.source})"
        )
        print(f"  palette     : {' '.join(s.hex for s in tc.palette)}")

    merged_into = None
    if args.merge_into is not None:
        # Splice the freshly built planet(s) into an existing catalogue instead of writing a
        # lone file. Without this the fast path gives you a briefing but the SITE still does
        # not have the planet — so the link in the post you just wrote would 404. Curation
        # ranks, palettes and tours are all re-derived at web-build time, so a merged record
        # needs nothing further; only `attach_systems` is a pipeline-time batch pass, and it
        # is re-run below over the whole set so the new planet links to its siblings and they
        # link back to it.
        # The weekly refresh only pulls planets with a distance (plus the curated list), so a
        # merged planet without one would be reported as removed and then dropped again.
        no_distance = [r.pl_name for r in archive_rows
                       if r.sy_dist is None and r.pl_name not in CURATED_NAMES]
        if no_distance:
            raise SystemExit(
                f"Refusing to merge {', '.join(no_distance)}: the Archive has no distance "
                "(sy_dist), so the next catalogue refresh would drop it. Use --out instead."
            )
        existing = PlanetsFile.model_validate_json(args.merge_into.read_text())
        archive_snapshot = (existing.provenance or {}).get("archive_snapshot")
        if archive_snapshot is not None:
            # Only acknowledge Archive rows whose records were actually rebuilt.
            built_ids = {r.id for r in records}
            hashes = fingerprint_rows([
                asdict(row) for row in archive_rows if _slug(row.pl_name) in built_ids
            ]).rows
            archive_snapshot = {
                **archive_snapshot, "rows": {**archive_snapshot["rows"], **hashes},
            }
            archive_snapshot["n"] = len(archive_snapshot["rows"])
        by_id = {r.id: r for r in existing.planets}
        added = [r.id for r in records if r.id not in by_id]
        replaced = [r.id for r in records if r.id in by_id]
        for rec in records:
            by_id[rec.id] = rec
        records = list(by_id.values())
        merged_into = (existing, added, replaced)

    # Batch pass: link planets that share a host star (needs the whole set to group).
    attach_systems(records)

    if merged_into is not None:
        existing, added, replaced = merged_into
        # Keep the file's own generated_at: this is the same catalogue with a planet spliced
        # in, not a fresh build, and the drift manifest is keyed off the release it belongs to.
        out = write_planets(
            records, existing.generated_at, args.merge_into,
            archive_snapshot=archive_snapshot,
            # Untouched planets still come from the file's original queries: keep them, so
            # snapshot_at stays the oldest input rather than becoming today's.
            inherited_upstream=(existing.provenance or {}).get("upstream"),
        )
        print(f"\nMerged into {out}: {len(added)} added, {len(replaced)} replaced, "
              f"{len(records)} planets total.")
        if added:
            print(f"  added: {', '.join(added)}")
        print("\nThe site is built from the RELEASE asset, not this file. To publish:")
        print("  scripts/release-data.sh")
        print("  git add data/RELEASE && git commit -m 'Data release …' && git push")
        print("  (the deploy webhook rebuilds from the new tag)")
        return

    out = write_planets(records, generated_at, args.out, archive_snapshot=archive_snapshot)
    n = len(records)
    print(f"\nWrote {n} planet(s) -> {out}  ({hits} from cache, {n - hits} rebuilt)")


def cmd_drift(args: argparse.Namespace) -> None:
    """Report whether the Archive has moved since the last release — or write the manifest that
    becomes the next baseline. Always exits 0 on success: the answer is the output, not the exit
    code, so a "yes it changed" run is not a failed workflow step."""
    from pipeline.drift import build_manifest, compare, diff_catalogues, load_baseline

    if args.diff_against is not None:
        d = diff_catalogues(args.diff_against, args.planets)
        print(json.dumps({**asdict(d), "summary": d.summary()}, indent=2, sort_keys=True))
        print(f"\n{d.summary()}")
        out = os.environ.get("GITHUB_OUTPUT")
        if args.github_output and out:
            with open(out, "a") as fh:
                fh.write(f"summary={d.summary()}\n")
                fh.write(f"recoloured={len(d.recoloured)}\n")
                fh.write(f"roman_changed={len(d.roman_changed)}\n")
        return

    if args.emit_manifest is not None:
        manifest = build_manifest(args.planets)
        args.emit_manifest.parent.mkdir(parents=True, exist_ok=True)
        args.emit_manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True))
        arch = manifest["archive"]
        print(
            f"Wrote {args.emit_manifest}: {manifest['catalogue']['planets']} planets built, "
            f"{arch['fingerprint']['n']} in the gated Archive set (gate v{arch['gate_version']})"
        )
        return

    report = compare(load_baseline(args.baseline))
    print(report.to_json())
    print(f"\n{report.headline()} — {report.reason}")
    if report.added:
        shown = report.added[:20]
        print(f"  new: {', '.join(shown)}" + (" …" if len(report.added) > len(shown) else ""))
    if report.removed:
        print(f"  gone: {', '.join(report.removed[:20])}")

    out = os.environ.get("GITHUB_OUTPUT")
    if args.github_output and out:
        with open(out, "a") as fh:
            fh.write(f"drift={'true' if report.drift else 'false'}\n")
            fh.write(f"headline={report.headline()}\n")
            fh.write(f"added={len(report.added)}\nremoved={len(report.removed)}\n")


def main() -> None:
    parser = argparse.ArgumentParser(prog="pipeline")
    sub = parser.add_subparsers(required=True)

    p_build = sub.add_parser("build", help="Generate planet colours and write planets.json")
    p_build.add_argument(
        "--source",
        choices=("catalog", "demo"),
        default="catalog",
        help="catalog = real Exoplanet Archive planets (default); demo = synthetic archetypes",
    )
    p_build.add_argument(
        "--bulk",
        type=int,
        default=None,
        metavar="N",
        help="Scaled catalog: curated planets + nearest N well-characterised Archive planets",
    )
    p_build.add_argument(
        "--planet",
        action="append",
        default=None,
        metavar="NAME",
        help="One-planet fast path: build just this Archive pl_name (repeatable). Use with "
        "--out so the release planets.json is left alone. This is the newsjack path — a "
        "planet in the news that postdates the release can be coloured in ~5 minutes.",
    )
    p_build.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        metavar="PATH",
        help=f"Where to write the JSON (default: {DEFAULT_OUT})",
    )
    p_build.add_argument(
        "--merge-into",
        type=Path,
        default=None,
        metavar="PATH",
        help="Splice the built planet(s) into an existing catalogue instead of writing a lone "
        "file, replacing any record with the same id and re-linking stellar systems. This is "
        "how a newsjacked planet reaches the SITE: merge, then scripts/release-data.sh, then "
        "commit data/RELEASE. Overrides --out.",
    )
    p_build.add_argument("--limit", type=int, default=None, help="Only build the first N planets")
    p_build.add_argument("--no-cache", action="store_true", help="Bypass the TAP disk cache")
    p_build.add_argument(
        "--targets-only", action="store_true", help="(reserved) restrict to CGI targets"
    )
    p_build.set_defaults(func=cmd_build, targets_only=False)

    p_drift = sub.add_parser(
        "drift",
        help="Ask the Archive whether anything changed since the last data release",
    )
    p_drift.add_argument(
        "--baseline",
        type=Path,
        default=None,
        metavar="PATH",
        help="Manifest to compare against. Omit to fetch the release pinned in data/RELEASE.",
    )
    p_drift.add_argument(
        "--emit-manifest",
        type=Path,
        default=None,
        metavar="PATH",
        help="Instead of comparing, write the manifest for the built data/planets.json",
    )
    p_drift.add_argument(
        "--planets",
        type=Path,
        default=Path("data/planets.json"),
        help="Path to planets.json when emitting a manifest (default: data/planets.json)",
    )
    p_drift.add_argument(
        "--diff-against",
        type=Path,
        default=None,
        metavar="PATH",
        help="Compare a previous planets.json against --planets and report what actually moved",
    )
    p_drift.add_argument(
        "--github-output",
        action="store_true",
        help="Also append drift=/headline= to $GITHUB_OUTPUT for a workflow step",
    )
    p_drift.set_defaults(func=cmd_drift)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
