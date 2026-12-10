"""Cahoy grid provider, exercised against the real committed grid in data/cahoy_grid/.

If the grid is ever removed these are skipped (the provider raises ProviderUnavailable),
so the suite still passes with no grid — matching the router's fallback contract.
"""

from __future__ import annotations

import numpy as np
import pytest

from pipeline.config import GRID_NM
from pipeline.spectrum.base import ProviderUnavailable
from pipeline.spectrum.cahoy_grid import make_cahoy
from pipeline.spectrum.router import choose_model


def _cahoy_or_skip(**kw):
    try:
        return make_cahoy(**kw)
    except ProviderUnavailable:
        pytest.skip("Cahoy grid not installed")


def test_cahoy_jupiter_has_methane_absorption():
    p = _cahoy_or_skip(semi_major_axis_au=2.0, metallicity=1.0)
    alb = p.geometric_albedo(np.array([500.0, 890.0]))
    assert np.all((alb >= 0) & (alb <= 1))
    assert alb[1] < alb[0], "near-IR methane band should be darker than the visible"


def test_cahoy_albedo_on_full_grid_is_bounded():
    p = _cahoy_or_skip(semi_major_axis_au=5.0, metallicity=1.0)
    alb = p.geometric_albedo(GRID_NM)
    assert alb.shape == GRID_NM.shape
    assert np.all((alb >= 0) & (alb <= 1))


def test_router_selects_cahoy_for_cool_giant_when_grid_present():
    try:
        make_cahoy(semi_major_axis_au=2.0, metallicity=1.0)
    except ProviderUnavailable:
        pytest.skip("Cahoy grid not installed")
    chosen = choose_model(
        equilibrium_temp_k=220.0, radius_r_earth=13.0, mass_m_earth=800.0,
        semi_major_axis_au=2.1, teff_k=5800.0,
    )
    assert chosen.source == "cahoy"


def test_grid_point_is_picked_by_starlight_not_raw_distance():
    """GJ 9066 c: 0.88 AU from a 0.002 L_sun M dwarf, ~65 K. By raw distance it got the warm,
    cloud-free 0.8 AU spectrum (dark cyan); by starlight it is a 10 AU world (bright cream)."""
    from pipeline.spectrum.cahoy_grid import grid_albedo_at, sun_equivalent_au

    assert sun_equivalent_au(0.88, 0.002) == pytest.approx(19.68, rel=1e-3)
    assert sun_equivalent_au(0.88, None) == 0.88  # unknown luminosity: raw distance
    p = _cahoy_or_skip(semi_major_axis_au=0.88, metallicity=14.0, luminosity_lsun=0.002)
    want = grid_albedo_at(GRID_NM, dist_au=10.0, metallicity=14.0)
    np.testing.assert_allclose(p.geometric_albedo(GRID_NM), want)


# --- Model class follows the planet's MASS, not the metallicity relation ------------------
# Through the real mass->metallicity relation (parametric._metallicity): a 1 M_J planet gets
# Z ~ 9.7x, nearer the Neptune grid's 10x than the Jupiter grid's 3x, so choosing the class by
# metallicity alone rendered Jupiter twins with the Neptune models (blue-grey #c0cdde).
_SUN = dict(teff_k=5772.0, luminosity_lsun=1.0)


def _routed_point(**kw):
    try:
        make_cahoy(semi_major_axis_au=2.0, metallicity=1.0)
    except ProviderUnavailable:
        pytest.skip("Cahoy grid not installed")
    chosen = choose_model(**kw, **_SUN)
    assert chosen.source == "cahoy"
    return chosen


def _hex_under_sun(provider):
    from pipeline.colour.cie import reflected_flux_to_colour
    from pipeline.illuminant.blackbody import SUN

    star = SUN.spectrum(GRID_NM)
    return reflected_flux_to_colour(
        provider.geometric_albedo(GRID_NM) * star, method="full-spectrum", illuminant_flux=star
    )


def test_jupiter_twin_routes_to_jupiter_class_and_is_warm():
    chosen = _routed_point(
        equilibrium_temp_k=110.0, radius_r_earth=11.2, mass_m_earth=317.8, semi_major_axis_au=5.2
    )
    assert chosen.metallicity > 5.5  # the relation really does put it in "Neptune" territory
    assert chosen.provider._point.planet == "Jupiter"
    assert chosen.provider._point.dist_au == 5.0
    r, _, b = _hex_under_sun(chosen.provider).srgb
    assert r >= b, "a Jupiter twin should be cream/off-white, not blue-grey"


def test_saturn_mass_routes_to_jupiter_class():
    chosen = _routed_point(
        equilibrium_temp_k=81.0, radius_r_earth=9.4, mass_m_earth=95.2, semi_major_axis_au=9.5
    )
    assert chosen.provider._point.planet == "Jupiter"


def test_neptune_mass_routes_to_neptune_class_and_is_blue():
    chosen = _routed_point(
        equilibrium_temp_k=50.0, radius_r_earth=3.9, mass_m_earth=17.1, semi_major_axis_au=30.0
    )
    assert chosen.provider._point.planet == "Neptune"
    r, _, b = _hex_under_sun(chosen.provider).srgb
    assert b > r


def test_class_falls_back_to_radius_when_mass_missing():
    from pipeline.spectrum.cahoy_grid import cahoy_class

    assert cahoy_class(mass_m_earth=None, radius_r_earth=11.0, metallicity=12.0) == "Jupiter"
    assert cahoy_class(mass_m_earth=None, radius_r_earth=4.0, metallicity=2.0) == "Neptune"
    assert cahoy_class(mass_m_earth=None, radius_r_earth=None, metallicity=2.0) == "Jupiter"


def test_grid_albedo_at_respects_class():
    """The migration slider's reference marks use the same class rule as the colour."""
    from pipeline.spectrum.cahoy_grid import grid_albedo_at

    _cahoy_or_skip(semi_major_axis_au=2.0, metallicity=1.0)
    jup = grid_albedo_at(GRID_NM, dist_au=5.0, metallicity=9.7, mass_m_earth=317.8)
    want = grid_albedo_at(GRID_NM, dist_au=5.0, metallicity=3.0, mass_m_earth=317.8)
    nep = grid_albedo_at(GRID_NM, dist_au=5.0, metallicity=9.7, mass_m_earth=17.0)
    np.testing.assert_allclose(jup, want)
    assert not np.allclose(jup, nep)


# --- No orbit / no luminosity: distance from temperature, not a fixed 2 AU ----------------
def test_missing_orbit_uses_temperature_distance():
    from pipeline.spectrum.cahoy_grid import sun_equivalent_au_from_temperature

    assert sun_equivalent_au_from_temperature(278.6) == pytest.approx(1.0)
    assert sun_equivalent_au_from_temperature(88.1) == pytest.approx(10.0, rel=1e-2)
    # A 60 K giant with no semi-major axis is a ~21 AU world -> the 10 AU point, not 2 AU.
    p = _cahoy_or_skip(semi_major_axis_au=None, metallicity=3.0, equilibrium_temp_k=60.0,
                       mass_m_earth=317.8)
    assert p._point.dist_au == 10.0
    # A 300 K one is ~0.86 AU -> the 0.8 AU point.
    p = _cahoy_or_skip(semi_major_axis_au=None, metallicity=3.0, equilibrium_temp_k=300.0,
                       mass_m_earth=317.8)
    assert p._point.dist_au == 0.8


def test_missing_luminosity_uses_temperature_distance():
    """A 0.88 AU orbit around an unknown-luminosity star at 65 K is a ~18 AU world."""
    p = _cahoy_or_skip(semi_major_axis_au=0.88, metallicity=3.0, luminosity_lsun=None,
                       equilibrium_temp_k=65.0, mass_m_earth=317.8)
    assert p._point.dist_au == 10.0


def test_missing_luminosity_wide_orbit_stays_cold():
    """A self-luminous wide companion (WD 0806-661 b-like: ~2500 AU, internal heat ~300 K, no
    host luminosity) must not be pulled to a warm grid point by its internal temperature."""
    p = _cahoy_or_skip(semi_major_axis_au=2500.0, metallicity=3.0, luminosity_lsun=None,
                       equilibrium_temp_k=300.0, mass_m_earth=2400.0)
    assert p._point.dist_au == 10.0
