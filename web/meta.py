"""Per-page metadata: what a link to this site says when it travels.

Every page used to ship one shared `<meta name="description">` and nothing else, so all ~5.8k
planet pages were indistinguishable to a search engine and unfurled as a bare URL in Slack,
iMessage, Discord and X. This module builds the per-page title / description / Open Graph /
Twitter set, plus sitemap.xml and robots.txt.

Descriptions are generated from the record, never hand-written, so they cannot go stale
against the data. They keep the site's honesty rule: the colour is always described as
modelled, and a microlensing planet says outright that its light is never isolable.

Absolute URLs: Open Graph wants them, and several unfurlers refuse relative ones outright.
The canonical origin is not knowable from the repo, so it is a build input (`--base-url` /
`SITE_BASE_URL`). With no base URL configured the tags still emit, using root-relative paths
-- correct for most unfurlers, and the sitemap is skipped rather than published wrong.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from pipeline.classify import planet_type
from pipeline.colour.family import colour_family
from pipeline.models import PlanetRecord
from pipeline.rights import RIGHTS

SITE_NAME = "Exoplanet Palette"
TAGLINE = "The colour scheme of every known exoplanet, derived from physics."

# Distance is stored in parsecs but shown in light-years everywhere (friendlier to non-astronomers).
_LY_PER_PC = 3.26156

# Colour families as they read in a sentence. The bucket names are filter chips; two of them
# ("white", "dark") are lightness buckets rather than hues and need hedging so the sentence
# doesn't claim a hue the planet hasn't got.
_FAMILY_PHRASE = {
    "teal": "teal",
    "azure": "azure",
    "blue": "blue",
    "periwinkle": "periwinkle",
    "green": "green",
    "gold": "gold",
    "orange": "orange",
    "red": "red",
    "pink": "pink",
    "violet": "violet",
    "brown": "brown",
    "grey": "grey",
    "white": "near-white",
    "dark": "near-black",
}


@dataclass(frozen=True)
class PageMeta:
    """One page's share identity. `image` and `url` are page-relative; `absolute()` on the
    Site turns them into the absolute URLs Open Graph asks for."""

    title: str  # the <title> and og:title
    description: str
    path: str  # site-root-relative, e.g. "/planet/hd-189733-b.html"
    image: str | None = None  # site-root-relative PNG path
    image_alt: str | None = None
    noindex: bool = False
    in_sitemap: bool = True
    # Sitemap hints. Planet pages are the long tail; the hubs change every build.
    priority: str = "0.5"
    changefreq: str = "monthly"


@dataclass(frozen=True)
class Site:
    """Build-time site identity. `base_url` is the canonical origin, without a trailing slash."""

    base_url: str = ""
    default_image: str = "/og/default.png"
    pages: list[PageMeta] = field(default_factory=list)
    # Visitor analytics. `posthog_key` is a PostHog *project* token (the public, write-only
    # `phc_...` one that ships in the page, not a personal API key). Empty is the default and
    # means no analytics code is emitted at all — which is what every local preview and every
    # worktree's `exohub serve` should be, since a browsing session on :8800 otherwise lands
    # in the same dashboard as a real visitor. Set it only for the deploy build.
    posthog_key: str = ""
    posthog_api_host: str = "https://eu.i.posthog.com"
    posthog_assets_host: str = "https://eu-assets.i.posthog.com"
    # Contact address, shown in the footer and on /about and /press. Not a build input:
    # RIGHTS.contact is the single place the address is written (the planets.json header
    # carries the same field), so changing it there changes it everywhere.
    contact_email: str = RIGHTS.contact

    def absolute(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}" if self.base_url else path


def _light_years(distance_pc: float | None) -> int | None:
    if not distance_pc or distance_pc <= 0:
        return None
    return int(round(distance_pc * _LY_PER_PC))


# How each size class reads mid-sentence. Written out rather than derived from TYPE_LABELS by
# lowercasing, because three of the six labels carry a proper noun: naive lowercasing gives
# "a hot jupiter" and "a super-earth".
_TYPE_PHRASE = {
    "rocky": "a rocky world",
    "super-earth": "a super-Earth",
    "neptune": "a Neptune-like world",
    "gas-giant": "a gas giant",
    "hot-jupiter": "a hot Jupiter",
    "unknown": "a planet",
}


def _type_phrase(rec: PlanetRecord) -> str:
    key = planet_type(
        rec.params.radius_r_earth, rec.params.mass_m_earth, rec.params.equilibrium_temp_k
    )
    return _TYPE_PHRASE.get(key, "a planet")


def colour_phrase(rec: PlanetRecord) -> str:
    """The colour family as it reads in a sentence ("azure", "near-black"). One source for
    the title, the description and the on-page answer line, so they cannot disagree about
    what colour word a planet gets."""
    return _FAMILY_PHRASE.get(colour_family(tuple(rec.true_colour.srgb)), "distinctive")


def colour_verb(rec: PlanetRecord) -> str:
    """ "modelled" for the catalogue, "measured" for the five solar-system anchors whose
    swatch comes from a real reflected-light spectrum. The honesty rule cuts both ways:
    calling Earth's measured colour "modelled" understates the one place we have ground
    truth."""
    return "measured" if rec.provenance == "measured-albedo" else "modelled"


def planet_description(rec: PlanetRecord) -> str:
    """One honest sentence-pair, ~150-200 chars: what it is, where it is, what colour we
    model it as, and the fact that the colour is modelled.

    It opens with the planet's own name, and not only because that reads better. Type + host
    + distance + colour is NOT unique: all seven TRAPPIST-1 planets are rocky worlds 41
    light-years away in the same colour family, and shipped the same sentence -- which is the
    duplicate-description problem this module exists to fix, one level down.
    """
    colour = rec.true_colour
    family = colour_phrase(rec)
    ly = _light_years(rec.params.distance_pc)
    # Solar-system anchors orbit "Sun" in the archive's naming; in prose it takes the article.
    host = "the Sun" if rec.host_star.name == "Sun" else rec.host_star.name
    where = f"orbiting {host}"
    if ly:
        where += f", {ly:,} light-year{'s' if ly != 1 else ''} away"

    lead = f"{rec.name} is {_type_phrase(rec)} {where}."
    colour_bit = f" {colour_verb(rec).capitalize()} reflected-light colour: {family}, {colour.hex}."
    if not rec.is_light_isolable:
        tail = (
            " Found by microlensing — no telescope can ever isolate its light, so this"
            " palette is model-only."
        )
    else:
        tail = " Derived from physics, not photographed."
    return lead + colour_bit + tail


def planet_meta(rec: PlanetRecord) -> PageMeta:
    # One title pattern for all ~5.8k pages, decided once: name, honest verb, colour word,
    # hex. "HD 189733 b — modelled azure #2fa1ff · Exoplanet Palette" answers "what colour
    # is X" in the tab and the SERP without a question-mark gimmick, and the verb keeps the
    # honesty rule where it is most visible. Titles are a modest CTR lever, not a ranking
    # one — do not run a second pattern beside this.
    return PageMeta(
        title=(
            f"{rec.name} — {colour_verb(rec)} {colour_phrase(rec)}"
            f" {rec.true_colour.hex} · {SITE_NAME}"
        ),
        description=planet_description(rec),
        path=f"/planet/{rec.id}",
        image=f"/og/{rec.id}.png",
        image_alt=(
            f"{rec.name} rendered in its {colour_verb(rec)} colour {rec.true_colour.hex}, "
            f"beside its five-stop palette"
        ),
        priority="0.6",
    )


def planet_jsonld(rec: PlanetRecord, site: Site) -> str:
    """One minimal schema.org block per planet page, for machines that read pages rather
    than render them. Deliberately small: `CreativeWork` will never produce a rich result
    for this content, so the value is being parsed cleanly by AI answer surfaces, and a
    licence a machine can read. No `BreadcrumbList` — there is no breadcrumb UI to describe.

    The name and description restate the honest verb ("modelled"/"measured"); everything
    here is derived from the same record as the visible page, so the two cannot disagree.
    """
    data = {
        "@context": "https://schema.org",
        "@type": "CreativeWork",
        "name": f"{rec.name} — {colour_verb(rec)} reflected-light colour",
        "description": planet_description(rec),
        "url": site.absolute(f"/planet/{rec.id}"),
        "image": site.absolute(f"/og/{rec.id}.png"),
        # The derived colour is CC BY 4.0 (LICENSE-DATA); the licence is the one field an
        # automated reuser actually acts on.
        "license": "https://creativecommons.org/licenses/by/4.0/",
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": site.absolute("/")},
        "about": {"@type": "Thing", "name": rec.name},
    }
    # "</" never appears in this data today, but a description containing "</script>" would
    # end the tag mid-JSON; the escaped form parses identically.
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


def static_pages(n_planets: int) -> list[PageMeta]:
    """The hub pages. Descriptions say what you can DO there, not what the site is."""
    n = f"{n_planets:,}"
    return [
        PageMeta(
            title=SITE_NAME,
            description=(
                f"The colour of {n} real exoplanets, computed from their reflected-light "
                "spectra. Search, filter and sort the whole catalogue by colour, size and "
                "temperature — and see how much of each colour survives Roman's three filters."
            ),
            path="/",
            priority="1.0",
            changefreq="weekly",
        ),
        PageMeta(
            title=f"How we get the colours · {SITE_NAME}",
            description=(
                "Albedo spectrum times host-star spectrum, convolved with the CIE 1931 "
                "colour-matching functions, converted to sRGB. Every assumption stated: "
                "cloud state, metallicity, phase angle."
            ),
            path="/how",
            priority="0.8",
        ),
        PageMeta(
            title=f"Compare planets · {SITE_NAME}",
            description=(
                "Put any two exoplanets side by side: colour, palette, spectrum, host star "
                "and the orbital numbers that drive them."
            ),
            path="/compare",
            priority="0.7",
        ),
        PageMeta(
            title=f"Colour census · {SITE_NAME}",
            description=(
                f"What colour is the galaxy? The whole modelled catalogue of {n} exoplanets as "
                "one dataset — which colours are common, which are rare, and why."
            ),
            path="/census",
            priority="0.7",
        ),
        PageMeta(
            title=f"Your sky tonight · {SITE_NAME}",
            description=(
                "Which exoplanet host stars are above your horizon right now, where to look, "
                "and what equipment you would need to see each one."
            ),
            path="/sky",
            priority="0.7",
        ),
        PageMeta(
            title=f"Guided tours · {SITE_NAME}",
            description=(
                "Curated walks through the catalogue: the darkest worlds, the bluest, the "
                "ones you could almost see from your garden."
            ),
            # No trailing slash: every link to the tours index is `/tours`, and the canonical
            # has to be the form the links use or the two disagree about which URL the page is.
            path="/tours",
            priority="0.7",
        ),
        PageMeta(
            title=f"About · {SITE_NAME}",
            description=(
                "What this site is, who makes it, and how to reach them: every exoplanet's "
                "colour computed from physics, by one person, on evenings and weekends."
            ),
            path="/about",
            priority="0.6",
        ),
        PageMeta(
            title=f"Images and information for writing about this site · {SITE_NAME}",
            description=(
                "Press assets for Exoplanet Palette: ready-to-publish images with captions, "
                "credit lines and licences, copy in three lengths, the facts and figures, "
                "and how to describe computed colours honestly."
            ),
            path="/press",
            priority="0.5",
        ),
        PageMeta(
            title=f"Sources and credits · {SITE_NAME}",
            description=(
                "Every scientific input behind these colours, credited: the NASA Exoplanet "
                "Archive, the albedo models, the measured solar-system spectra, and the "
                "colour-science library that does the CIE maths."
            ),
            path="/credits",
            priority="0.4",
        ),
        PageMeta(
            title=f"Glossary · {SITE_NAME}",
            description=(
                "Every piece of jargon on this site in plain English — albedo, equilibrium "
                "temperature, metallicity, phase angle, coronagraph."
            ),
            path="/glossary",
            priority="0.4",
        ),
    ]


def tour_meta(tour_id: str, title: str, blurb: str, n_stops: int) -> PageMeta:
    # The fixed sentence goes first: every tour intro runs past 300 characters, and a cut at
    # the end used to drop it and leave the intro broken off mid-word.
    desc = f"A guided tour of {n_stops} planets, ordered and explained. {blurb}"
    if len(desc) > 300:
        desc = desc[:299].rsplit(" ", 1)[0] + "…"
    return PageMeta(
        title=f"{title} · Guided tour · {SITE_NAME}",
        description=desc,
        path=f"/tours/{tour_id}",
        priority="0.6",
    )


def roman_meta() -> PageMeta:
    """The target board. Not in static_pages() because the page is conditional — it is only
    built when the curated board file resolves — and a sitemap must not name a 404."""
    return PageMeta(
        title=f"The Roman target board · {SITE_NAME}",
        description=(
            "The shortlist of exoplanets the Roman Coronagraph could measure in colour "
            "rather than model: predicted colours now, empty slots waiting for real data, "
            "and a clock counting down to launch."
        ),
        path="/roman",
        priority="0.8",
        changefreq="weekly",
    )


def not_found_meta() -> PageMeta:
    return PageMeta(
        title=f"404 · off the chart · {SITE_NAME}",
        description="No such page. Here is a random world instead.",
        path="/404.html",
        noindex=True,
        in_sitemap=False,
    )


# ── sitemap / robots ────────────────────────────────────────────────────────────────────


def sitemap_xml(site: Site, lastmod: str | None = None) -> str:
    """One urlset for the whole site. ~5.8k URLs is an order of magnitude inside the 50,000
    URL / 50 MB limit, so it stays a single uncompressed file with no index.

    Pages with a card image also get an `<image:image>` entry — image search is the one
    surface where 5.8k distinct planet renders can compete, and the card PNG is never an
    `<img>` on the page, so the sitemap is the only way a crawler learns it exists. Bare
    `<image:loc>` only: Google dropped `title`/`caption` support in 2022."""
    rows = []
    for page in site.pages:
        if not page.in_sitemap or page.noindex:
            continue
        row = [f"    <loc>{escape(site.absolute(page.path))}</loc>"]
        if lastmod:
            row.append(f"    <lastmod>{escape(lastmod)}</lastmod>")
        row.append(f"    <changefreq>{page.changefreq}</changefreq>")
        row.append(f"    <priority>{page.priority}</priority>")
        if page.image:
            row.append(
                "    <image:image>"
                f"<image:loc>{escape(site.absolute(page.image))}</image:loc>"
                "</image:image>"
            )
        rows.append("  <url>\n" + "\n".join(row) + "\n  </url>")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"\n'
        '        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">\n'
        + "\n".join(rows)
        + "\n</urlset>\n"
    )


def robots_txt(site: Site) -> str:
    # /fragments/ holds ~5.8k headless peek partials -- no <head>, no canonical, no title, and
    # a near-duplicate of the planet page they belong to. They are fetched by the hold-to-peek
    # gesture, never navigated to, so they have no business in an index: left crawlable they
    # are thin duplicate content at catalogue scale, which is exactly the shape a scaled-content
    # assessment lands on. Disallowed here rather than noindex'd because they are fragments
    # with nowhere to put a meta tag.
    lines = ["User-agent: *", "Allow: /", "Disallow: /fragments/", ""]
    if site.base_url:
        lines.append(f"Sitemap: {site.absolute('/sitemap.xml')}")
        lines.append("")
    return "\n".join(lines)
