"""PICASO provider + anchor verification.

Runs against the COMMITTED PICASO spectra in data/picaso_spectra/ (so no 7 GB opacity DB or
isolated venv is needed at test time). The cache lookup tests need nothing else and FAIL if a
committed spectrum stops resolving — the silent skip here is how the whole cache went dead
once. Tests that read built colours from data/planets.json skip when it is absent.
"""

from __future__ import annotations

import pathlib

import numpy as np
import pytest

from pipeline.config import GRID_NM
from pipeline.models import PlanetsFile
from pipeline.spectrum import router
from pipeline.spectrum.base import ProviderUnavailable
from pipeline.spectrum.picaso_model import PICASO_CLOUD_STATE, make_picaso

_PLANETS_JSON = pathlib.Path("data/planets.json")
_BY_ID = (
    {p.id: p for p in PlanetsFile.model_validate_json(_PLANETS_JSON.read_text()).planets}
    if _PLANETS_JSON.exists()
    else {}
)
needs_planets = pytest.mark.skipif(not _BY_ID, reason="data/planets.json not present")

# HD 189733 b's Archive parameters (Dec 2026 release) — no planets.json dependency.
_HD189733B = dict(
    equilibrium_temp_k=1209.0, radius_r_earth=12.67, mass_m_earth=359.1,
    semi_major_axis_au=0.031, teff_k=5052.0,
)


def test_hd189733b_routes_to_cached_picaso():
    """Archive revisions to mass/radius/T_eq must not orphan the committed spectrum."""
    chosen = router.choose_model(**_HD189733B, planet_id="hd-189733-b")
    assert chosen.source == "picaso"
    # The record states what was modelled: the spectrum's own metallicity, cloud-free.
    assert chosen.metallicity == 1.0
    assert "cloud-free" in chosen.cloud_state


def test_picaso_label_never_claims_clouds_it_did_not_model():
    # GJ 1214 b's parametric label is "partial cloud + haze"; its PICASO run is cloud-free.
    chosen = router.choose_model(
        equilibrium_temp_k=567.0, radius_r_earth=2.73, mass_m_earth=8.41,
        semi_major_axis_au=0.0149, teff_k=3101.0, planet_id="gj-1214-b",
    )
    assert chosen.source == "picaso"
    assert chosen.cloud_state == PICASO_CLOUD_STATE


def test_hd189733b_picaso_spectrum_is_blue():
    """ANCHOR (external truth): HD 189733 b's reflected light is BLUE (Hubble measured it)."""
    p = make_picaso(**_HD189733B, metallicity=1.0, planet_id="hd-189733-b")
    alb = p.geometric_albedo(np.array([450.0, 700.0]))
    assert alb[0] > alb[1], f"blue expected: A(450)={alb[0]:.3f} A(700)={alb[1]:.3f}"


@needs_planets
def test_hd189733b_true_colour_is_blue():
    rec = _BY_ID["hd-189733-b"]
    if rec.params.spectrum_source != "picaso":
        pytest.skip("planets.json predates the id-keyed PICASO cache; regenerate the data")
    r, g, b = rec.true_colour.srgb
    assert b > r, f"HD 189733 b should be blue (B>R), got {rec.true_colour.srgb}"


# --- The whole point: PICASO differentiates hot Jupiters (parametric made them near-identical) ---
@needs_planets
def test_picaso_differentiates_hot_jupiters():
    ids = ["hd-189733-b", "51-peg-b", "hd-209458-b", "wasp-12-b", "wasp-43-b"]
    recs = [_BY_ID[i] for i in ids if i in _BY_ID]
    if not all(r.params.spectrum_source == "picaso" for r in recs):
        pytest.skip("hot Jupiters not all built with PICASO")
    hexes = {r.true_colour.hex for r in recs}
    assert len(hexes) >= 3, f"expected varied hot-Jupiter colours, got {hexes}"


def test_picaso_albedo_bounded():
    p = make_picaso(**_HD189733B, metallicity=1.0, planet_id="hd-189733-b")
    alb = p.geometric_albedo(GRID_NM)
    assert alb.shape == GRID_NM.shape and np.all((alb >= 0) & (alb <= 1))


def test_unavailable_without_cache_or_venv(monkeypatch, tmp_path):
    # Point the cache at an empty dir and disable the venv path -> must raise, not crash.
    from pipeline.spectrum import picaso_model

    monkeypatch.setattr(picaso_model, "SPECTRA_CACHE_DIR", tmp_path)
    monkeypatch.setenv("PICASO_VENV_PYTHON", str(tmp_path / "nope"))
    monkeypatch.delenv("PICASO_OPACITY_DB", raising=False)
    with pytest.raises(ProviderUnavailable):
        make_picaso(equilibrium_temp_k=1200.0, radius_r_earth=12.0, mass_m_earth=300.0,
                    teff_k=5500.0, metallicity=1.0, planet_id="hd-189733-b")


# --- Cache integrity: every committed spectrum belongs to a planet that routes to it --------
_CACHE_DIR = pathlib.Path("data/picaso_spectra")
_CACHED_IDS = sorted(f.stem.removeprefix("picaso_") for f in _CACHE_DIR.glob("picaso_*.npz"))


def test_every_cached_spectrum_records_its_inputs():
    """Each .npz has stored inputs (embedded or in inputs.json), and the manifest names no
    spectrum that no longer exists."""
    from pipeline.spectrum.picaso_model import INPUTS_MANIFEST, stored_inputs

    assert _CACHED_IDS, "no committed PICASO spectra found"
    for pid in _CACHED_IDS:
        assert stored_inputs(pid) is not None, f"{pid}: no recorded inputs"
    import json

    listed = set(json.loads((_CACHE_DIR / INPUTS_MANIFEST).read_text())["spectra"])
    missing = listed - set(_CACHED_IDS)
    assert not missing, f"manifest lists missing spectra: {missing}"


@pytest.mark.parametrize("pid", _CACHED_IDS)
def test_cached_spectrum_inputs_route_to_picaso(pid):
    """With the inputs it was computed from, the router picks this cached spectrum."""
    from pipeline.spectrum.picaso_model import stored_inputs

    s = stored_inputs(pid)
    chosen = router.choose_model(
        equilibrium_temp_k=s["equilibrium_temp_k"], radius_r_earth=s["radius_r_earth"],
        mass_m_earth=s["mass_m_earth"], semi_major_axis_au=s.get("semi_major_axis_au"),
        teff_k=s["teff_k"], planet_id=pid,
    )
    assert chosen.source == "picaso"


@needs_planets
@pytest.mark.parametrize("pid", _CACHED_IDS)
def test_cached_spectrum_matches_a_catalogue_planet_that_routes_to_picaso(pid):
    """A renamed/removed planet would leave an orphan .npz the router never reaches — and a
    planet whose new Archive values route it away from PICASO would too. Both fail here."""
    import warnings

    from pipeline.spectrum.picaso_model import PicasoCacheDriftWarning

    assert pid in _BY_ID, f"{pid}: cached PICASO spectrum matches no catalogue id (renamed?)"
    rec = _BY_ID[pid]
    p = rec.params
    with warnings.catch_warnings():
        warnings.simplefilter("error", PicasoCacheDriftWarning)  # current data must not drift
        chosen = router.choose_model(
            equilibrium_temp_k=p.model_temp_k or p.equilibrium_temp_k,
            radius_r_earth=p.radius_r_earth, mass_m_earth=p.mass_m_earth,
            semi_major_axis_au=p.semi_major_axis_au, teff_k=rec.host_star.teff_k,
            luminosity_lsun=rec.host_star.luminosity_lsun, planet_id=pid,
        )
    assert chosen.source == "picaso"


def test_cache_hit_warns_when_archive_inputs_drift():
    from pipeline.spectrum.picaso_model import PicasoCacheDriftWarning

    drifted = dict(_HD189733B, mass_m_earth=_HD189733B["mass_m_earth"] * 1.5)
    with pytest.warns(PicasoCacheDriftWarning, match="mass_m_earth"):
        p = make_picaso(**drifted, metallicity=1.0, planet_id="hd-189733-b")
    assert p.metallicity == 1.0  # still served: the warning flags it, it does not drop it


def test_cache_hit_is_silent_within_tolerance():
    import warnings

    from pipeline.spectrum.picaso_model import PicasoCacheDriftWarning

    nudged = dict(_HD189733B, equilibrium_temp_k=_HD189733B["equilibrium_temp_k"] * 1.02)
    with warnings.catch_warnings():
        warnings.simplefilter("error", PicasoCacheDriftWarning)
        make_picaso(**nudged, metallicity=1.0, planet_id="hd-189733-b")


def test_embedded_inputs_take_precedence_and_missing_inputs_warn(tmp_path, monkeypatch):
    """New runner output embeds its inputs; an old spectrum with no record at all warns."""
    from pipeline.spectrum import picaso_model
    from pipeline.spectrum.picaso_model import PicasoCacheDriftWarning, stored_inputs

    monkeypatch.setattr(picaso_model, "SPECTRA_CACHE_DIR", tmp_path)
    wl = np.linspace(350, 1000, 651)
    np.savez(tmp_path / "picaso_new-b.npz", wl_nm=wl, albedo=np.full_like(wl, 0.1),
             metallicity=1.0, input_equilibrium_temp_k=1000.0, input_teff_k=5000.0,
             input_radius_r_earth=12.0, input_mass_m_earth=300.0, input_semi_major_axis_au=0.03)
    np.savez(tmp_path / "picaso_old-b.npz", wl_nm=wl, albedo=np.full_like(wl, 0.1),
             metallicity=1.0)
    assert stored_inputs("new-b")["teff_k"] == 5000.0
    assert stored_inputs("old-b") is None
    with pytest.warns(PicasoCacheDriftWarning, match="records no input"):
        make_picaso(equilibrium_temp_k=1000.0, radius_r_earth=12.0, mass_m_earth=300.0,
                    teff_k=5000.0, metallicity=1.0, planet_id="old-b")
