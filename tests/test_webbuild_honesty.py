"""Site-build honesty fixes: solar-system share cards, exoplanet counts, tour descriptions,
apostrophe-safe Alpine expressions, and the --out guard that stops a build deleting the repo."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.test_meta import _record
from web.build import _card_spec, _env, _refuse_unsafe_out
from web.meta import static_pages, tour_meta


def test_measured_anchor_card_says_measured_and_not_zero_light_years():
    jupiter = _record(provenance="measured-albedo", params={"distance_pc": 0.0000146})
    spec = _card_spec(jupiter)
    assert "MEASURED" in spec.caption and "MODELLED" not in spec.caption
    assert not any(f.startswith("0 light") for f in spec.facts)
    assert "In our own solar system" in spec.facts


def test_exoplanet_card_keeps_modelled_caption_and_distance():
    spec = _card_spec(_record())
    assert spec.caption == "MODELLED · NOT PHOTOGRAPHED"
    assert "65 light-years away" in spec.facts


def test_tour_description_keeps_its_sentence_and_ends_on_a_word():
    blurb = "Worlds whose clouds and hazes " * 20
    desc = tour_meta("t", "T", blurb.strip(), 9).description
    assert desc.startswith("A guided tour of 9 planets")
    assert len(desc) <= 300 and desc.endswith("…") and not desc[:-1].endswith(" ")
    assert desc[:-1].split()[-1] in blurb.split()


def test_home_description_counts_exoplanets_with_a_comma():
    home = next(p for p in static_pages(5870) if p.path == "/")
    assert "5,870 real exoplanets" in home.description


def test_real_image_alt_survives_an_apostrophe_in_the_name():
    tpl = _env().from_string(
        "{% set rec = r %}<img :alt=\"{{ (rec.name ~ ': real ')|tojson|forceescape }}"
        " + curObs().band + ' image'\">"
    )
    html = tpl.render(r={"name": "Teegarden's Star b"})
    attr = re.search(r':alt="([^"]*)"', html).group(1)
    # What Alpine evaluates is the attribute after entity decoding: the apostrophe must sit
    # inside a double-quoted JS string, not close a single-quoted one.
    import html as h
    import json

    js = h.unescape(attr)
    name, end = json.JSONDecoder().raw_decode(js)
    assert name == "Teegarden's Star b: real " and js[end:].startswith(" + curObs()")
    # And no template still drops a raw name into a single-quoted JS string.
    for f in Path("web/templates").rglob("*.html"):
        assert "'{{ rec.name" not in f.read_text(), f


@pytest.mark.parametrize("bad", [".", "..", "/", "~"])
def test_build_refuses_to_wipe_cwd_ancestors_home_or_root(bad):
    with pytest.raises(ValueError):
        _refuse_unsafe_out(Path(bad).expanduser())


def test_build_accepts_a_normal_output_dir(tmp_path):
    _refuse_unsafe_out(tmp_path / "dist")
    _refuse_unsafe_out(Path("dist"))


def test_earth_at_zero_distance_still_says_solar_system():
    earth = _record(provenance="measured-albedo", params={"distance_pc": 0.0})
    assert "In our own solar system" in _card_spec(earth).facts


_REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "bad", ["web", "web/templates", "web/newdir", "pipeline", "data", "tests", "web/build.py"]
)
def test_build_refuses_tracked_repo_dirs(bad):
    """`--out web` would rmtree the templates; `--out data` the catalogue."""
    with pytest.raises(ValueError, match="tracked|catalogue"):
        _refuse_unsafe_out(_REPO / bad)


def test_build_refuses_a_dir_holding_the_planets_file(tmp_path):
    pj = tmp_path / "cat" / "planets.json"
    with pytest.raises(ValueError, match="catalogue"):
        _refuse_unsafe_out(tmp_path / "cat", planets_json=pj)
    with pytest.raises(ValueError):
        _refuse_unsafe_out(tmp_path, planets_json=pj)
    _refuse_unsafe_out(tmp_path / "dist", planets_json=pj)


def test_build_refuses_the_repo_root_and_its_parents():
    for bad in (_REPO, _REPO.parent):
        with pytest.raises(ValueError):
            _refuse_unsafe_out(bad)


def test_build_allows_untracked_dist_dirs_in_the_repo():
    _refuse_unsafe_out(_REPO / "dist")
    _refuse_unsafe_out(_REPO / "dist-preview")


def test_build_falls_back_to_known_source_dirs_without_git(monkeypatch):
    monkeypatch.setattr("web.build._tracked_paths", lambda repo: None)
    with pytest.raises(ValueError):
        _refuse_unsafe_out(_REPO / "web")
    _refuse_unsafe_out(_REPO / "dist")
