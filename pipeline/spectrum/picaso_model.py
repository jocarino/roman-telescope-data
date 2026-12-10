"""PICASO reflected-light albedo provider (main-env side).

PICASO's numba pins NumPy <= 2.4, which conflicts with the project's 2.5, so PICASO **cannot
run in the main venv**. Instead the heavy run happens in an isolated venv via
`pipeline/spectrum/picaso_runner.py`, which writes a small `.npz` albedo cache. This module
just **loads that cache** — and, if configured, invokes the runner as a subprocess to generate
a missing spectrum on demand.

Activation (env vars, see docs/picaso-runbook.md):
    PICASO_VENV_PYTHON  -> interpreter of the isolated picaso venv (e.g. .venv-picaso/bin/python)
    PICASO_REFDATA      -> cloned reference/ dir
    PICASO_OPACITY_DB   -> path to opacities_*.db

If a spectrum is neither cached nor generatable (no venv/data), `make_picaso` raises
ProviderUnavailable and the router falls back — the fallback contract is preserved.
"""

from __future__ import annotations

import json
import os
import subprocess
import warnings
from functools import lru_cache
from pathlib import Path

import numpy as np

from pipeline.config import SPECTRA_CACHE_DIR
from pipeline.spectrum.base import ProviderUnavailable

# PICASO v1 runs are cloud-free (see picaso_runner.py); the label a PICASO-built record carries
# when the parametric model's own label would claim clouds.
PICASO_CLOUD_STATE = "cloud-free (PICASO radiative transfer)"


# The Archive inputs each cached spectrum was computed from. New runs embed them in the .npz
# (`input_<name>` keys, see picaso_runner.py); spectra committed before that carry none, so
# their inputs live in this sidecar instead.
INPUTS_MANIFEST = "inputs.json"

# Relative drift from the stored value beyond which a cached spectrum is flagged as stale.
# Temperature and the star set the chemistry and the illuminant the run assumed, so they are
# held tighter than radius/mass, which only enter through gravity.
DRIFT_TOLERANCE: dict[str, float] = {
    "equilibrium_temp_k": 0.05,
    "teff_k": 0.03,
    "radius_r_earth": 0.10,
    "mass_m_earth": 0.10,
}


class PicasoCacheDriftWarning(UserWarning):
    """A cached PICASO spectrum was computed from Archive values that have since moved."""


class PicasoProvider:
    """Loads a precomputed albedo curve (from the isolated-venv runner) and interpolates.
    `metallicity` is the value the spectrum was actually computed at (x solar)."""

    def __init__(self, wavelengths_nm: np.ndarray, albedo: np.ndarray, metallicity: float):
        self._wl = wavelengths_nm
        self._albedo = albedo
        self.metallicity = metallicity

    def geometric_albedo(self, wavelengths_nm: np.ndarray) -> np.ndarray:
        wl = np.asarray(wavelengths_nm, dtype=float)
        return np.clip(np.interp(wl, self._wl, self._albedo), 0.0, 1.0)


def cache_path(planet_id: str) -> Path:
    """Keyed by planet id, not by a hash of its Archive parameters: a hash orphaned every
    committed spectrum the first time the Archive revised a mass or the metallicity relation
    changed, silently dropping every planet back to parametric."""
    return SPECTRA_CACHE_DIR / f"picaso_{planet_id}.npz"


def _load(cache_file: Path) -> PicasoProvider:
    d = np.load(cache_file)
    return PicasoProvider(d["wl_nm"], d["albedo"], float(d["metallicity"]))


@lru_cache(maxsize=4)
def _manifest(cache_dir: Path) -> dict[str, dict[str, float]]:
    path = cache_dir / INPUTS_MANIFEST
    if not path.exists():
        return {}
    return json.loads(path.read_text()).get("spectra", {})


def stored_inputs(planet_id: str, cache_file: Path | None = None) -> dict[str, float] | None:
    """The inputs a cached spectrum was computed from: embedded in the .npz if the runner
    wrote them, else from the sidecar manifest. None if neither records them."""
    cache_file = cache_file or cache_path(planet_id)
    if cache_file.exists():
        d = np.load(cache_file)
        embedded = {k: float(d[f"input_{k}"]) for k in DRIFT_TOLERANCE if f"input_{k}" in d}
        if len(embedded) == len(DRIFT_TOLERANCE):
            return embedded
    entry = _manifest(cache_file.parent).get(planet_id)
    return dict(entry) if entry is not None else None


def check_drift(planet_id: str, current: dict[str, float | None],
                cache_file: Path | None = None) -> list[str]:
    """Compare the current Archive values against the ones the cached spectrum was computed
    from; warn (PicasoCacheDriftWarning) for every input that moved beyond DRIFT_TOLERANCE.
    The cache is keyed by planet id so an Archive revision cannot silently orphan it — the
    price is that it cannot silently go stale either, which is what this check is for.
    Returns the drift messages (empty when everything is within tolerance)."""
    stored = stored_inputs(planet_id, cache_file)
    if stored is None:
        msg = (f"PICASO cache for {planet_id!r} records no input parameters; cannot tell "
               f"whether it still matches the Archive. Add it to {INPUTS_MANIFEST}.")
        warnings.warn(msg, PicasoCacheDriftWarning, stacklevel=3)
        return [msg]
    drifts = []
    for key, tol in DRIFT_TOLERANCE.items():
        now, then = current.get(key), stored.get(key)
        if now is None or then is None or then == 0:
            continue
        rel = abs(now - then) / abs(then)
        if rel > tol:
            drifts.append(f"{key} {then:g} -> {now:g} ({rel:+.0%}, tolerance {tol:.0%})")
    if drifts:
        msg = (f"STALE PICASO SPECTRUM for {planet_id!r}: Archive inputs moved since it was "
               f"computed: {'; '.join(drifts)}. Regenerate it (docs/picaso-runbook.md).")
        warnings.warn(msg, PicasoCacheDriftWarning, stacklevel=3)
        return [msg]
    return []


def _try_generate(cache_file: Path, *, eqt, radius, mass, teff, metallicity, semi_major) -> bool:
    """Invoke the isolated-venv runner to produce the spectrum. Returns True on success."""
    venv_py = os.environ.get("PICASO_VENV_PYTHON", ".venv-picaso/bin/python")
    if not Path(venv_py).exists() or "PICASO_OPACITY_DB" not in os.environ:
        return False
    # Invoke the runner by FILE PATH: it is standalone (no `pipeline.*` imports), so it runs
    # in the isolated venv which has picaso+numpy but not the pipeline package.
    runner = Path(__file__).with_name("picaso_runner.py")
    cmd = [
        venv_py, str(runner),
        "--eqt", str(eqt), "--radius", str(radius), "--mass", str(mass),
        "--teff", str(teff), "--metallicity", str(metallicity),
        "--semi-major", str(semi_major if semi_major is not None else 0.05),
        "--out", str(cache_file),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=1200)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False
    return cache_file.exists()


def make_picaso(
    *,
    equilibrium_temp_k: float | None,
    radius_r_earth: float | None,
    mass_m_earth: float | None,
    teff_k: float,
    metallicity: float,
    semi_major_axis_au: float | None = None,
    planet_id: str | None = None,
    **_ignored,
) -> PicasoProvider:
    """Factory for the router. Loads a cached PICASO spectrum, generating it via the isolated
    venv if configured. Raises ProviderUnavailable if unavailable."""
    if planet_id is None:
        raise ProviderUnavailable("PICASO cache is keyed by planet id; none given.")
    cache_file = cache_path(planet_id)
    if cache_file.exists():
        check_drift(planet_id, {
            "equilibrium_temp_k": equilibrium_temp_k, "teff_k": teff_k,
            "radius_r_earth": radius_r_earth, "mass_m_earth": mass_m_earth,
        }, cache_file)
        return _load(cache_file)

    if radius_r_earth is None or mass_m_earth is None or equilibrium_temp_k is None:
        raise ProviderUnavailable("PICASO needs radius, mass and equilibrium temperature.")
    if _try_generate(
        cache_file, eqt=equilibrium_temp_k, radius=radius_r_earth, mass=mass_m_earth,
        teff=teff_k, metallicity=metallicity, semi_major=semi_major_axis_au,
    ):
        return _load(cache_file)

    raise ProviderUnavailable(
        "No cached PICASO spectrum and the isolated picaso venv/data is not configured "
        "(set PICASO_VENV_PYTHON + PICASO_OPACITY_DB + PICASO_REFDATA)."
    )
