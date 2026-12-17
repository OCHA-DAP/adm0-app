"""Write the build page's change list, text and tables into their own folder."""

import json
from shutil import copy2
from typing import TYPE_CHECKING

from pipeline.config import prepare_dir

from ._10_tiles import LAYERS
from .common import BASE, STEPS, connect, curated_dir, finish, stage_dir

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

REF = prepare_dir / "ref.parquet"
DESCRIPTIONS = curated_dir / "descriptions.json"
PATH = curated_dir / "path.json"
PAGE = curated_dir / "page.json"
LABELS = stage_dir("05") / "labels.geojson"
# The stages whose change lists the page shows.
LIST_STAGES = ("05", "08") if BASE == "un" else ("06", "08")
# How the page describes a flag it lists but does not apply.
FLAGGED = (
    {"method": "for information, not applied", "source": "World Bank"}
    if BASE == "wb"
    else None
)
ISLANDS = stage_dir("08") / "new_islands.parquet"
# M49 has no row for Taiwan, which OSM border tiles name as TWN.
EXTRA_NAMES = {"TWN": "Taiwan Province of China"}


def _coast_text(c: dict) -> str:
    """Describe the land an entity gains, loses, drops and adds along its coast."""
    parts = [f"gains {c['gained_km2']:,.1f} km²", f"loses {c['lost_km2']:,.1f} km²"]
    if c["dropped_km2"]:
        parts.append(f"drops {c['dropped_km2']:,.1f} km² of islands")
    if c["islands"]:
        parts.append(f"adds {c['islands']} islands ({c['added_km2']:,.1f} km²)")
    return (
        f"{c['values'][0]['un_name']} {', '.join(parts[:-1])} and {parts[-1]} "
        "along its coast."
    )


def _generated(c: dict) -> dict:
    """Return the title, text, method and source of a record the build lists."""
    v = (c.get("values") or [{}])[0]
    if c["type"] == "line_update":
        x, y = c["codes"]
        adopted = {"method": "UN line adopted", "source": "UN Geodata 2025"}
        return {
            "title": f"{x} and {y} {'border' if FLAGGED else 'line'}",
            **(FLAGGED or adopted),
        }
    if c["type"] == "un_error":
        un, cell = v["un_name"], v["gaul_name"]
        return {
            "title": f"{un} land other datasets assign to {cell}",
            **(FLAGGED or {"method": "not applied", "source": "UN Geodata"}),
        }
    if c["type"] == "coast":
        return {
            "title": f"{v['un_name']} coastline",
            "text": _coast_text(c),
            "method": "S2Coast land clipped to the extended units",
            "source": "S2Coast-2023 Sentinel-2 coastline",
        }
    if c["type"] == "land_area":
        return {
            "title": v["gaul_name"],
            "method": "information only, not applied",
            "source": "Disputed area outlines",
        }
    if c["type"] == "new_island":
        return {
            "title": f"{v['un_name']}, a new entity",
            "method": "Voronoi cell",
            "source": "S2Coast-2023 Sentinel-2 coastline",
        }
    return {}


def _described(records: list[dict]) -> list[dict]:
    """Give each record its title and text, curated text first, with sources."""
    curated = json.loads(DESCRIPTIONS.read_text())
    required = [
        c["id"]
        for c in records
        if c["id"][0] == "C" or c["type"] in ("new_island", "land_area", "group_split")
    ]
    untitled = [
        i for i in required if i[0] in "CS" and not curated.get(i, {}).get("title")
    ]
    if (
        missing := [i for i in required if not curated.get(i, {}).get("sources")]
        + untitled
    ):
        msg = f"no description with sources in {DESCRIPTIONS.name}: {missing}"
        raise ValueError(msg)
    if unknown := sorted(set(curated) - {c["id"] for c in records}):
        msg = f"{DESCRIPTIONS.name} has unknown ids: {unknown}"
        raise ValueError(msg)
    for c in records:
        entry = curated.get(c["id"], {})
        auto = {} if c["id"][0] in "CS" else _generated(c)
        texts = [entry.get("text"), auto.get("text")]
        c["title"] = entry.get("title") or auto["title"]
        c["description"] = " ".join(t.strip() for t in texts if t)
        c["method"] = entry.get("method") or auto["method"]
        c["source"] = entry.get("source") or auto["source"]
        c["sources"] = entry.get("sources", [])
    return records


def _labels(conn: DuckDBPyConnection, changes: list[dict]) -> dict:
    """Add a label on the largest part of each new island to stage 05's labels."""
    empty = {"type": "FeatureCollection", "features": []}
    labels = json.loads(LABELS.read_text()) if BASE == "un" else empty
    names = {
        c["id"]: c["values"][0]["gaul_name"]
        for c in changes
        if c["type"] in STEPS["islands"]
    }
    rows = conn.execute(f"""--sql
        SELECT change_id, round(km2, 3), ST_X(center), ST_Y(center) FROM (
            SELECT *, (ST_MaximumInscribedCircle(geometry)).center AS center
            FROM (FROM '{ISLANDS}' WHERE list_contains({list(names)}, change_id)
                  QUALIFY row_number() OVER (
                      PARTITION BY change_id ORDER BY km2 DESC) = 1))
    """).fetchall()
    labels["features"] += [
        {
            "type": "Feature",
            "properties": {"change": change, "text": names[change], "km2": km2},
            "geometry": {"type": "Point", "coordinates": [x, y]},
        }
        for change, km2, x, y in rows
    ]
    return labels


def _steps() -> list[dict]:
    """Return the page's steps with the change types each applies."""
    steps = json.loads(PATH.read_text())
    if [s["id"] for s in steps] != list(STEPS):
        msg = f"path.json steps differ from {list(STEPS)}"
        raise ValueError(msg)
    return [s | {"types": STEPS[s["id"]]} for s in steps]


def main() -> None:
    """Write the described change list, the page's steps and the tables it loads."""
    folder = stage_dir("11")
    conn = connect()
    lists = [stage_dir(s) / "changes.json" for s in LIST_STAGES]
    merged = _described([c for path in lists for c in json.loads(path.read_text())])
    out = folder / "changes.json"
    out.write_text(json.dumps(merged, ensure_ascii=False))
    conn.execute(f"""--sql
        COPY (SELECT id, type, title, km2, units, method, source, description
              FROM read_json('{out}'))
        TO '{folder / "changes.csv"}' (HEADER)
    """)
    rows = conn.execute(
        f"SELECT iso3, name_m49 FROM '{REF}' WHERE iso3 <> ''"
    ).fetchall()
    names = dict(rows) | EXTRA_NAMES
    (folder / "names.json").write_text(json.dumps(names, ensure_ascii=False))
    crosswalk = [stage_dir("05") / "crosswalk.csv"] if BASE == "un" else []
    tables = [*crosswalk, curated_dir / "stages.json"]
    for path in tables:
        copy2(path, folder)
    labels = _labels(conn, merged)
    (folder / "labels.geojson").write_text(json.dumps(labels, ensure_ascii=False))
    (folder / "path.json").write_text(json.dumps(_steps(), ensure_ascii=False))
    tiled = [n for n in LAYERS if (stage_dir("10") / f"{n}.pmtiles").exists()]
    page = json.loads(PAGE.read_text()) | {"layers": tiled}
    (folder / "page.json").write_text(json.dumps(page, ensure_ascii=False))
    labels_in = [LABELS] if BASE == "un" else []
    inputs = [*tables, *lists, *labels_in, ISLANDS, PATH, PAGE, DESCRIPTIONS, REF]
    finish(conn, "11", inputs)
