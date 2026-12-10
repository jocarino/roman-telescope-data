# Spectrum engines & the router

The albedo A(λ) that drives every colour comes from a `SpectrumProvider`. Three exist, and a
**router** (`pipeline/spectrum/router.py`) picks the best *available* one per planet, falling
back gracefully. The chosen engine is recorded on each record as `params.spectrum_source` and
shown in the "How to read this" panel — a run with no grid/opacity data simply reports
`parametric` everywhere, never silently.

## Preference order

| Planet type | Preference (first available wins) |
|---|---|
| rocky (< 2 R⊕) | `parametric` only |
| cool giant (T_eq < 500 K) | `cahoy` → `picaso` → `parametric` |
| hot / other giant | `picaso` → `parametric` |
| everything else | `parametric` |

`parametric` is always available, so there is always an answer. Cahoy/PICASO "light up"
automatically once their data is installed — **no code changes.** In the deployed full
catalog (release `data-20261210-1129`: 5,898 records) the mix is **4,544 parametric / 1,342
cahoy / 7 picaso** — PICASO active for selected targets via its committed spectrum cache (see
Provider 3) — plus the five solar-system anchors, which use measured albedo spectra.

## Provider 1 — parametric (always on)

`pipeline/spectrum/parametric.py`. Maps equilibrium temperature + radius to an albedo regime
via documented physical heuristics. Fast, offline, no data. Good enough for a striking
gallery; coarse (planets in the same temperature bucket look similar).

## Provider 2 — Cahoy et al. 2010 grid  ✅ INCLUDED

`pipeline/spectrum/cahoy_grid.py`. Precomputed geometric-albedo spectra (0° phase) for cool
Jupiter/Neptune-class planets — the Roman community reference set. **The grid is committed to
this repo** at `data/cahoy_grid/` (16 points: Jupiter 1×/3×, Neptune 10×/30×, at 0.8/2/5/10 AU;
~260 KB), so it is active out of the box for genuinely cool giants (T_eq < 500 K).

Data credit: **Cahoy, Marley & Fortney 2010, ApJ 724, 189.** Source tarball:
`https://roman.ipac.caltech.edu/data/sims/cahoy2010_spectra.tgz`.

To regenerate the grid from scratch:

```bash
curl -L https://roman.ipac.caltech.edu/data/sims/cahoy2010_spectra.tgz -o cahoy.tgz
tar xzf cahoy.tgz -C /tmp/cahoy
uv run python -m pipeline.spectrum.cahoy_ingest /tmp/cahoy   # -> data/cahoy_grid/*.csv + manifest.json
```

Each CSV has two columns `wavelength_nm, geometric_albedo`. Grid-point selection
(`make_cahoy`) is in two steps:

1. **Model class from mass** (`cahoy_class`): planets of ≥ 0.25 M_J (~79 M⊕, just below
   Saturn) use the Jupiter models, lighter ones the Neptunes. With no mass, radius stands in
   (≥ 8 R⊕ → Jupiter). The class is *not* taken from metallicity: the mass–metallicity relation
   (`parametric._metallicity`, Z = 9.7 · M_J^−0.45) gives a 1 M_J planet Z ≈ 10×, which is
   Neptune-grid territory, and it stays above the 1×–30× midpoint until ~3.6 M_J.
2. **Nearest point within the class** in (log-distance, log-metallicity) — so metallicity only
   picks 1× vs 3× (Jupiters) or 10× vs 30× (Neptunes). Distance is the **Sun-equivalent**
   distance a/√L. When the luminosity is unknown it falls back to the model temperature,
   (278.6 K / T)² AU, or the raw orbit, whichever is colder (more distant) — both err warm,
   since the raw orbit assumes a Sun-bright host and a wide companion's temperature can be
   its own internal heat.

The chosen spectrum is then interpolated onto the CIE grid. (Bilinear interpolation across the
surrounding points is a straightforward upgrade from the v1 nearest-neighbour.) The migration
slider's Cahoy reference marks (`modelspace.cahoy_reference_points`) use the same class rule.

Note on scope: Cahoy models *cool, reflected-light-dominated* giants. Hot young imaged giants
(HR 8799, etc.) look hot in the archive (`pl_eqt` ~1000 K+), but that is *internal* heat, not
irradiation — the router now selects by the **irradiation** temperature in such cases, so at
their true ~45 K they route to Cahoy and render the correct cold-giant colours (see the
ARTIFACT — FIXED entry in `docs/picaso-runbook.md`). Genuinely hot irradiated giants go to
PICASO.

## Provider 3 — PICASO  ✅ ACTIVE (selected targets)

`pipeline/spectrum/picaso_model.py`. NASA's radiative-transfer package; the engine for
hot/exotic giants Cahoy does not cover. **As built** (full detail in
`docs/picaso-runbook.md`): PICASO cannot share the main venv (numba requires NumPy ≤ 2.4,
the project runs 2.5), so `pipeline/spectrum/picaso_runner.py` runs in a separate
`.venv-picaso` and writes small resampled `.npz` spectra to `data/picaso_spectra/`
(**committed**); `picaso_model.py` in the main venv just loads that cache and raises
`ProviderUnavailable` on a miss. The main pipeline, tests, and deploy therefore need
neither PICASO nor its opacity DB.

Disk (runner venv only): reference data ~179 MB; opacity DB ~7.34 GB (Zenodo record
14861730). All **build-time only**; it never enters the Docker image or the VPS. Verified
against both anchors: HD 189733 b comes out blue, and a cool Jupiter reproduces the Cahoy
grid. Any failure (missing lib, missing cache entry, run error) degrades cleanly to
`ProviderUnavailable` → the router falls back.

The cache is keyed by planet id, so an Archive revision never silently orphans a spectrum — and
so it cannot silently go stale either: every cache hit compares the current Archive inputs
(T_eq, host T_eff, radius, mass) against the ones the spectrum was computed from and raises a
`PicasoCacheDriftWarning` past a tolerance (5% / 3% / 10% / 10%). The runner embeds those inputs
in each new `.npz`; the spectra committed before that have them back-filled in
`data/picaso_spectra/inputs.json`. `tests/test_picaso.py` fails if a cached spectrum matches no
catalogue planet (a rename) or its planet no longer routes to PICASO.

## Why the fallback design

You can develop, test, build the site, and deploy with **zero** heavy data — everything runs
on `parametric`. Installing Cahoy and/or PICASO is a pure upgrade that changes *which* engine
each planet uses (and improves differentiation between similar planets) without touching the
colour pipeline, the web app, or the deploy. The `spectrum_source` field keeps it honest about
which engine actually produced each colour.
