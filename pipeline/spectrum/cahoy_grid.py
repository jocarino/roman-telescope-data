"""Cahoy et al. 2010 albedo-grid provider.

The Cahoy grid is a set of precomputed geometric-albedo spectra for Jupiter/Neptune-class
planets over a small parameter space: star-planet distance (≈0.8, 2, 5, 10 AU) × metallicity
(Jupiters at 1, 3× solar; Neptunes at 10, 30×), each PHASE-RESOLVED from 0° (full) to 180°
(new) in 10° steps. These are the reference spectra the Roman Coronagraph community uses.

This provider is ACTIVATED by populating `data/cahoy_grid/` with the grid files plus a
`manifest.json` (see `cahoy_ingest.py`); until then `make_cahoy()` raises ProviderUnavailable
and the router falls back. No grid files ship with the upstream distribution's licence bundle.

Expected layout (`data/cahoy_grid/manifest.json`):
    {
      "points": [
        {"dist_au": 2.0, "metallicity": 1.0, "cloud": "cahoy", "planet": "Jupiter",
         "phase_files": {"0": "Jupiter_1x_2AU_000deg.csv", "10": ..., ..., "180": ...}},
        ...
      ]
    }
Each referenced file is CSV with two columns: wavelength_nm, albedo (phase-resolved — the
non-zero-phase files include the brightness fall-off, not just a spectral shape).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from pipeline.config import CAHOY_GRID_DIR
from pipeline.spectrum.base import ProviderUnavailable


@dataclass(frozen=True)
class _GridPoint:
    dist_au: float
    metallicity: float
    cloud: str
    planet: str  # "Jupiter" | "Neptune" — the grid's model class
    # phase angle (deg, ascending) -> (wavelengths_nm, albedo)
    phases: dict[int, tuple[np.ndarray, np.ndarray]]


# --- Which of the grid's two model classes a planet belongs to ----------------------------
# The grid's Jupiters and Neptunes differ in more than metallicity (Cahoy et al. 2010 build
# them with different gravities and envelope masses), so the class is a statement about the
# PLANET — chosen from its mass — and metallicity only picks 1x/3x or 10x/30x within it.
# Choosing the class from metallicity alone sent Jupiter-mass planets to the Neptune models:
# the Thorngren relation (parametric._metallicity, Z = 9.7 M_J^-0.45) stays above the 1x-30x
# log-midpoint (~5.5x) up to ~3.6 M_J, so a 1 M_J Jupiter twin at 5 AU rendered blue-grey.
# 0.25 M_J (~79 M_earth): below Saturn (0.30 M_J) with margin, well above the Neptune class.
JUPITER_CLASS_MIN_MASS_M_EARTH = 0.25 * 317.8
# Mass unknown: a radius proxy. Cool Saturn-mass giants sit at ~9-10 R_earth and Neptune-class
# planets at ~4 R_earth; 8 R_earth splits them with room on both sides.
JUPITER_CLASS_MIN_RADIUS_R_EARTH = 8.0
# Neither known (never true for a catalogue planet past the completeness gate): metallicity,
# split at the log-midpoint between the classes' extremes (1x and 30x).
_CLASS_SPLIT_METALLICITY = 30.0**0.5


def _class_from_metallicity(metallicity: float) -> str:
    return "Jupiter" if metallicity < _CLASS_SPLIT_METALLICITY else "Neptune"


def cahoy_class(
    *,
    mass_m_earth: float | None,
    radius_r_earth: float | None,
    metallicity: float,
) -> str:
    """"Jupiter" or "Neptune": which of the grid's model classes this planet belongs to.
    Mass decides; radius stands in when mass is unknown; metallicity only as a last resort."""
    if mass_m_earth is not None and mass_m_earth > 0:
        return "Jupiter" if mass_m_earth >= JUPITER_CLASS_MIN_MASS_M_EARTH else "Neptune"
    if radius_r_earth is not None and radius_r_earth > 0:
        return "Jupiter" if radius_r_earth >= JUPITER_CLASS_MIN_RADIUS_R_EARTH else "Neptune"
    return _class_from_metallicity(metallicity)


@lru_cache(maxsize=4)  # the grid is ~300 files; load it once per process, not once per planet
def _load_manifest(grid_dir: Path) -> list[_GridPoint]:
    manifest = grid_dir / "manifest.json"
    if not grid_dir.exists() or not manifest.exists():
        raise ProviderUnavailable(
            f"Cahoy grid not found at {grid_dir} (no manifest.json). "
            "Populate it to activate the CahoyProvider; see docs."
        )
    spec = json.loads(manifest.read_text())
    points: list[_GridPoint] = []
    for p in spec.get("points", []):
        phase_files = p.get("phase_files")
        if not phase_files or "0" not in phase_files:
            continue  # a point without a full-phase spectrum is unusable
        phases: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        for deg_str, fname in phase_files.items():
            arr = np.loadtxt(grid_dir / fname, delimiter=",")
            phases[int(deg_str)] = (arr[:, 0], arr[:, 1])
        points.append(
            _GridPoint(
                dist_au=float(p["dist_au"]),
                metallicity=float(p["metallicity"]),
                cloud=str(p.get("cloud", "cahoy")),
                planet=str(p.get("planet") or _class_from_metallicity(float(p["metallicity"]))),
                phases=phases,
            )
        )
    if not points:
        raise ProviderUnavailable(f"Cahoy manifest at {grid_dir} lists no usable points.")
    return points


class CahoyProvider:
    """Nearest-point (in log-distance, log-metallicity) Cahoy albedo, interpolated onto the
    requested wavelength grid. Phase-resolved: `albedo_at_phase` linearly interpolates
    between the two bracketing phase spectra of the same grid point."""

    def __init__(self, point: _GridPoint):
        self._point = point
        self._degs = sorted(point.phases.keys())

    def geometric_albedo(self, wavelengths_nm: np.ndarray) -> np.ndarray:
        return self.albedo_at_phase(wavelengths_nm, 0.0)

    def albedo_at_phase(self, wavelengths_nm: np.ndarray, phase_deg: float) -> np.ndarray:
        wl = np.asarray(wavelengths_nm, dtype=float)
        degs = self._degs
        a = np.clip(phase_deg, degs[0], degs[-1])
        hi_i = int(np.searchsorted(degs, a))
        if degs[min(hi_i, len(degs) - 1)] == a or hi_i == 0:
            deg = degs[min(hi_i, len(degs) - 1)]
            wl_g, alb_g = self._point.phases[deg]
            return np.clip(np.interp(wl, wl_g, alb_g), 0.0, 1.0)
        lo, hi = degs[hi_i - 1], degs[hi_i]
        w = (a - lo) / (hi - lo)
        wl_lo, alb_lo = self._point.phases[lo]
        wl_hi, alb_hi = self._point.phases[hi]
        alb = (1.0 - w) * np.interp(wl, wl_lo, alb_lo) + w * np.interp(wl, wl_hi, alb_hi)
        return np.clip(alb, 0.0, 1.0)


# The grid's four native star-planet distances. Published values, not a discretisation we
# chose — `cahoy_reference_points` marks exactly these on the migration slider.
CAHOY_DISTANCES_AU: tuple[float, ...] = (0.8, 2.0, 5.0, 10.0)


def grid_albedo_at(
    wavelengths_nm: np.ndarray,
    *,
    dist_au: float,
    metallicity: float,
    mass_m_earth: float | None = None,
    radius_r_earth: float | None = None,
    grid_dir: Path = CAHOY_GRID_DIR,
) -> np.ndarray:
    """Full-phase albedo the grid itself publishes at one of its distances: the planet's model
    class (`cahoy_class`, from mass/radius), at the nearest metallicity within that class.

    Raises ProviderUnavailable when the grid is not installed, like every other entry point
    here, so callers can degrade rather than break.
    """
    points = _load_manifest(grid_dir)
    at_distance = [p for p in points if abs(p.dist_au - dist_au) < 1e-6]
    if not at_distance:
        raise ProviderUnavailable(f"Cahoy grid has no point at {dist_au} AU.")
    cls = cahoy_class(
        mass_m_earth=mass_m_earth, radius_r_earth=radius_r_earth, metallicity=metallicity
    )
    point = min(
        _in_class(at_distance, cls),
        key=lambda p: abs(np.log10(p.metallicity) - np.log10(max(metallicity, 0.1))),
    )
    return CahoyProvider(point).geometric_albedo(wavelengths_nm)


def _in_class(points: list[_GridPoint], cls: str) -> list[_GridPoint]:
    """The points of one model class; all points if the grid lacks that class entirely (a
    partial install), so selection degrades to nearest-metallicity rather than failing."""
    return [p for p in points if p.planet == cls] or points


def _nearest(
    points: list[_GridPoint], dist_au: float, metallicity: float, cls: str
) -> _GridPoint:
    """Nearest point in (log-distance, log-metallicity) WITHIN the planet's model class."""

    def cost(p: _GridPoint) -> float:
        return (np.log10(p.dist_au) - np.log10(max(dist_au, 0.1))) ** 2 + (
            np.log10(p.metallicity) - np.log10(max(metallicity, 0.1))
        ) ** 2

    return min(_in_class(points, cls), key=cost)


def sun_equivalent_au(semi_major_axis_au: float, luminosity_lsun: float | None) -> float:
    """The distance from the SUN that gets the same starlight as this orbit: a / sqrt(L).

    The grid's distances are Sun-relative, so this, not the raw orbit, is what picks a grid
    point. A giant at 0.9 AU from a 0.002 L_sun M dwarf is ~65 K — a 10 AU world, not a
    0.8 AU one. Unknown luminosity: the raw distance (the old behaviour)."""
    if luminosity_lsun is None or luminosity_lsun <= 0:
        return semi_major_axis_au
    return semi_major_axis_au / luminosity_lsun**0.5


# Zero-albedo, full-redistribution equilibrium temperature at 1 AU from the Sun (K):
# T_eq = 278.6 K * L^(1/4) / sqrt(a), so the Sun-equivalent distance is (278.6 / T_eq)^2.
_T_EQ_1AU_K = 278.6


def sun_equivalent_au_from_temperature(equilibrium_temp_k: float) -> float:
    """Sun-equivalent distance from the planet's temperature alone: (278.6 K / T)^2 AU.
    Needs no orbit and no luminosity, so it covers planets missing either."""
    return (_T_EQ_1AU_K / equilibrium_temp_k) ** 2


def _grid_distance(
    semi_major_axis_au: float | None,
    luminosity_lsun: float | None,
    equilibrium_temp_k: float | None,
) -> float:
    """Sun-equivalent distance used to pick a grid point: from the orbit + luminosity when both
    are known. Without luminosity, both fallbacks err warm -- the raw orbit assumes a Sun-bright
    host, and the temperature may be internal heat rather than starlight (a self-luminous wide
    companion such as WD 0806-661 b) -- so take the colder (more distant) of the two that exist.
    2 AU (a mid-grid guess) only when nothing at all is known."""
    if semi_major_axis_au is not None and luminosity_lsun is not None and luminosity_lsun > 0:
        return sun_equivalent_au(semi_major_axis_au, luminosity_lsun)
    candidates = []
    if equilibrium_temp_k is not None and equilibrium_temp_k > 0:
        candidates.append(sun_equivalent_au_from_temperature(equilibrium_temp_k))
    if semi_major_axis_au is not None and semi_major_axis_au > 0:
        candidates.append(semi_major_axis_au)
    return max(candidates) if candidates else 2.0


def make_cahoy(
    *,
    semi_major_axis_au: float | None,
    metallicity: float,
    luminosity_lsun: float | None = None,
    equilibrium_temp_k: float | None = None,
    mass_m_earth: float | None = None,
    radius_r_earth: float | None = None,
    grid_dir: Path = CAHOY_GRID_DIR,
    **_ignored,
) -> CahoyProvider:
    """Factory for the router. Raises ProviderUnavailable if the grid is not installed.

    The model class (Jupiter vs Neptune) comes from mass/radius (`cahoy_class`); distance from
    starlight (`_grid_distance`); metallicity then picks 1x/3x or 10x/30x within the class."""
    points = _load_manifest(grid_dir)  # raises ProviderUnavailable if absent
    dist = _grid_distance(semi_major_axis_au, luminosity_lsun, equilibrium_temp_k)
    cls = cahoy_class(
        mass_m_earth=mass_m_earth, radius_r_earth=radius_r_earth, metallicity=metallicity
    )
    return CahoyProvider(_nearest(points, dist, metallicity, cls))
