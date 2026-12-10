"""The file must say what built it and which upstream snapshot it was built from.

`schema_version` describes the record shape, and `pscomppars` is a live table — so two files
can agree on every version number and still be built from different data. These tests pin the
things that actually distinguish two builds.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from pipeline import provenance
from pipeline.config import ROMAN_CGI
from pipeline.demo_planets import demo_planets
from pipeline.emit.build import build_record
from pipeline.emit.writer import write_planets


@pytest.fixture(autouse=True)
def _clean_recorder():
    provenance.reset_queries()
    yield
    provenance.reset_queries()


def _write(tmp_path):
    pin = demo_planets()[0]
    rec = build_record(pin, [ROMAN_CGI], "2026-08-05T00:00:00+00:00")
    out = write_planets([rec], "2026-08-05T00:00:00+00:00", out=tmp_path / "planets.json")
    return json.loads(out.read_text())


def test_header_records_the_code_that_built_it(tmp_path):
    doc = _write(tmp_path)
    prov = doc["provenance"]

    assert prov["generated_at"] == "2026-08-05T00:00:00+00:00"
    assert prov["planet_count"] == 1
    # Run from a checkout, so the commit is knowable and must be there — a build that cannot
    # name its own code is the failure mode this block exists to prevent.
    assert prov["code"]["source"] == "git"
    assert len(prov["code"]["commit"]) == 40
    assert prov["code"]["dirty"] in (True, False)


def test_header_records_every_tap_query_with_its_own_timestamp(tmp_path):
    provenance.record_query(
        service="https://exoplanetarchive.ipac.caltech.edu/TAP/sync",
        table="pscomppars",
        adql="select top 5 pl_name from pscomppars",
        fetched_at="2026-06-01T09:00:00+00:00",
        fetched_at_source=provenance.FETCHED_AT_RECORDED,
        rows=5,
        from_cache=True,
    )
    provenance.record_query(
        service="https://exoplanetarchive.ipac.caltech.edu/TAP/sync",
        table="pscomppars",
        adql="select pl_name from pscomppars where pl_name = 'Earth'",
        fetched_at="2026-08-04T09:00:00+00:00",
        fetched_at_source=provenance.FETCHED_AT_RECORDED,
        rows=1,
        from_cache=False,
    )

    up = _write(tmp_path)["provenance"]["upstream"]

    assert [q["rows"] for q in up["queries"]] == [5, 1]
    # Verbatim, because a paraphrased query cannot be re-run.
    assert up["queries"][0]["adql"] == "select top 5 pl_name from pscomppars"
    # A file is only as fresh as its STALEST input: the two-month-old cached response bounds
    # the snapshot, not the fresh query and not generated_at.
    assert up["snapshot_at"] == "2026-06-01T09:00:00+00:00"
    assert up["newest_query_at"] == "2026-08-04T09:00:00+00:00"


def test_a_cache_hit_keeps_the_original_fetch_time(tmp_path, monkeypatch):
    """A rebuild off an old cache is an old snapshot. Inheriting the build's clock here would
    make a stale file look fresh — the exact claim the provenance block exists to refuse."""
    from pipeline.fetch import archive

    monkeypatch.setattr(archive, "_CACHE_DIR", tmp_path)
    query = "select top 1 pl_name from pscomppars"
    archive._cache_path(query).write_text(json.dumps([{"pl_name": "HD 189733 b"}]))
    archive._cache_meta_path(query).write_text(
        json.dumps({"query": query, "fetched_at": "2026-01-15T12:00:00+00:00"})
    )

    rows = archive._run_query(query, use_cache=True)

    assert rows == [{"pl_name": "HD 189733 b"}]
    (q,) = provenance.recorded_queries()
    assert q.fetched_at == "2026-01-15T12:00:00+00:00"
    assert q.fetched_at_source == provenance.FETCHED_AT_RECORDED
    assert q.from_cache is True
    assert q.rows == 1


def test_a_cache_entry_with_no_sidecar_falls_back_to_its_mtime(tmp_path, monkeypatch):
    """Caches written before the sidecar existed must still date themselves — approximately,
    and labelled as approximate, rather than silently borrowing the build's timestamp."""
    from pipeline.fetch import archive

    monkeypatch.setattr(archive, "_CACHE_DIR", tmp_path)
    query = "select top 2 pl_name from pscomppars"
    path = archive._cache_path(query)
    path.write_text(json.dumps([{"pl_name": "a"}, {"pl_name": "b"}]))
    old = datetime.now(UTC) - timedelta(days=30)
    import os

    os.utime(path, (old.timestamp(), old.timestamp()))

    archive._run_query(query, use_cache=True)

    (q,) = provenance.recorded_queries()
    assert q.fetched_at_source == provenance.FETCHED_AT_CACHE_MTIME
    assert q.fetched_at.startswith(old.strftime("%Y-%m-%d"))


def test_release_tag_is_null_until_stamped(tmp_path):
    """A locally built file was never published, and says so."""
    from scripts.stamp_release_tag import stamp

    out = tmp_path / "planets.json"
    doc = _write(tmp_path)
    assert doc["provenance"]["release_tag"] is None

    stamp(out, "data-20260805-1200")
    assert json.loads(out.read_text())["provenance"]["release_tag"] == "data-20260805-1200"


def test_stamping_a_file_with_no_provenance_refuses(tmp_path):
    """Publishing a file built by an older pipeline would ship an un-identifiable snapshot."""
    from scripts.stamp_release_tag import stamp

    old = tmp_path / "old.json"
    old.write_text(json.dumps({"schema_version": 5, "planets": []}))
    with pytest.raises(SystemExit, match="no provenance header"):
        stamp(old, "data-20260805-1200")


def test_stamp_to_a_staged_copy_leaves_the_original_untouched(tmp_path):
    """release-data.sh uploads a stamped copy; the real file changes only after the release."""
    from scripts.stamp_release_tag import stamp

    src = tmp_path / "planets.json"
    _write(tmp_path)
    before = src.read_text()
    staged = tmp_path / "stage" / "planets.json"
    staged.parent.mkdir()
    stamp(src, "data-20260805-1200", staged)
    assert src.read_text() == before
    assert json.loads(staged.read_text())["provenance"]["release_tag"] == "data-20260805-1200"
    assert not list(tmp_path.rglob(".*.tmp"))


@pytest.mark.parametrize("local_tag,fetched", [
    ("data-old", True), ("data-pinned", False), (None, False),
])
def test_fetch_data_replaces_only_a_stale_published_copy(tmp_path, monkeypatch, local_tag, fetched):
    """A copy of an older release is refreshed; the pinned one and local builds are kept."""
    from scripts import fetch_data

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    (tmp_path / "data").mkdir()
    (tmp_path / "data/RELEASE").write_text("data-pinned\n")
    local = json.dumps({"provenance": {"release_tag": local_tag}, "planets": []})
    (tmp_path / "data/planets.json").write_text(local)
    calls = []
    monkeypatch.setattr(fetch_data, "_get", lambda url, *a: calls.append(url) or b"new")
    fetch_data.main()
    assert bool(calls) is fetched
    assert (tmp_path / "data/planets.json").read_text() == ("new" if fetched else local)
    if fetched:
        assert calls[0].endswith("/data-pinned/planets.json")


def _fetch_setup(tmp_path, monkeypatch):
    from scripts import fetch_data

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    (tmp_path / "data").mkdir()
    (tmp_path / "data/RELEASE").write_text("data-pinned\n")
    calls = []
    monkeypatch.setattr(fetch_data, "_get", lambda url, *a: calls.append(url) or b"new")
    return fetch_data, calls


def test_fetch_data_never_writes_through_a_worktree_symlink(tmp_path, monkeypatch):
    """A worktree pinning an older release must not overwrite the shared (main's) catalogue."""
    fetch_data, calls = _fetch_setup(tmp_path, monkeypatch)
    shared = tmp_path / "main-planets.json"
    shared_text = json.dumps({"provenance": {"release_tag": "data-newer"}, "planets": []})
    shared.write_text(shared_text)
    link = tmp_path / "data/planets.json"
    link.symlink_to(shared)

    fetch_data.main()

    assert calls
    assert shared.read_text() == shared_text
    assert not link.is_symlink()
    assert link.read_text() == "new"


def test_fetch_data_keeps_a_symlink_that_already_matches(tmp_path, monkeypatch):
    fetch_data, calls = _fetch_setup(tmp_path, monkeypatch)
    shared = tmp_path / "main-planets.json"
    shared.write_text(json.dumps({"provenance": {"release_tag": "data-pinned"}, "planets": []}))
    (tmp_path / "data/planets.json").symlink_to(shared)
    fetch_data.main()
    assert not calls
    assert (tmp_path / "data/planets.json").is_symlink()


@pytest.mark.parametrize("content", ['{"planets": [', "", "[]"])
def test_fetch_data_refetches_a_corrupt_local_file(tmp_path, monkeypatch, content):
    """A truncated download is not an 'unpublished local build' and must be replaced."""
    fetch_data, calls = _fetch_setup(tmp_path, monkeypatch)
    (tmp_path / "data/planets.json").write_text(content)
    fetch_data.main()
    assert calls
    assert (tmp_path / "data/planets.json").read_text() == "new"


def _query(adql, fetched_at):
    return dict(service="tap", table="pscomppars", adql=adql, fetched_at=fetched_at,
                fetched_at_source="recorded", rows=1, from_cache=False)


def test_merge_keeps_the_oldest_upstream_snapshot():
    """Merging one planet into a weeks-old bulk file must not restamp it as today's snapshot."""
    old = {"snapshot_at": "2026-11-01T00:00:00+00:00",
           "queries": [_query("select bulk", "2026-11-01T00:00:00+00:00")]}
    provenance.record_query(**_query("select one", "2026-12-10T00:00:00+00:00"))
    up = provenance.build_provenance(planet_count=2, inherited_upstream=old).upstream
    assert up.snapshot_at == "2026-11-01T00:00:00+00:00"
    assert up.newest_query_at == "2026-12-10T00:00:00+00:00"
    assert [q.adql for q in up.queries] == ["select bulk", "select one"]


def test_merge_cli_carries_the_existing_upstream(tmp_path, monkeypatch):
    import argparse

    from pipeline import catalog, cli
    from pipeline.fetch.archive import ArchiveRecord

    row = dict.fromkeys(ArchiveRecord.__dataclass_fields__)
    row.update(pl_name="A b", hostname="A", pl_rade=1.0, pl_bmasse=1.0, pl_eqt=300.0,
               pl_orbsmax=1.0, st_teff=5000.0, st_rad=1.0, sy_dist=10.0, pl_orbeccen=0.0,
               disc_method="tran")
    monkeypatch.setattr(cli, "solar_system_planets", lambda: [])
    monkeypatch.setattr(catalog, "fetch_bulk", lambda *a, **kw: [ArchiveRecord(**row)])
    out = tmp_path / "planets.json"
    args = argparse.Namespace(source="catalog", bulk=10000, planet=None, targets_only=False,
                              no_cache=True, limit=None, merge_into=None, out=out)
    cli.cmd_build(args)
    doc = json.loads(out.read_text())
    bulk = _query("select bulk", "2026-11-01T00:00:00+00:00")
    doc["provenance"]["upstream"].update(snapshot_at=bulk["fetched_at"], queries=[bulk])
    out.write_text(json.dumps(doc))
    provenance.reset_queries()

    def fetch_by_names(*a, **kw):
        provenance.record_query(**_query("select one", "2026-12-10T00:00:00+00:00"))
        return [ArchiveRecord(**row)]

    monkeypatch.setattr(catalog, "fetch_by_names", fetch_by_names)
    args.bulk, args.planet, args.merge_into = None, ["A b"], out
    cli.cmd_build(args)

    up = json.loads(out.read_text())["provenance"]["upstream"]
    assert up["snapshot_at"] == "2026-11-01T00:00:00+00:00"
    assert {q["adql"] for q in up["queries"]} == {"select bulk", "select one"}
