"""Normalize downloaded sources into GeoParquet under ``tmp/prepare/``."""

import html
import json
import re
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING

from .config import (
    THREADS,
    download_dir,
    fresh,
    open_db,
    prepare_dir,
    record,
    write_parquet,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from duckdb import DuckDBPyConnection

logger = getLogger(__name__)

UNTERM_LANGS = ("English", "French", "Spanish", "Russian", "Chinese", "Arabic")
UNTERM_STATUS = {
    0: "Member State",
    1: "Observer State",
    2: "Member of specialized agencies",
}
UNGEODATA_STATUS = {
    0: "Antarctica",
    1: "State",
    2: "Occupied Palestinian Territory",
    3: "Non-Self-Governing Territory",
    4: "Territory",
    5: "Special Region or Province",
    99: "Undetermined",
}
# Line types from the UN Guidelines for the Publication of Maps, as line_type.
UNGEODATA_LINE_TYPE = {
    2: "special",
    3: "armistice",
    4: "separation",
    8: "autonomous",
    9: "sovereign",
}
# GDAL's row id, service bookkeeping and geometry (renamed), from the GeoJSON.
UNGEODATA_DROP = "'OGC_FID', 'globalid', 'SHAPE__Length', 'SHAPE__Area', 'geom'"
# S2Coast land is dissolved in blocks of this many degrees.
S2COAST_BLOCK = 10
OVERTURE_DROP = "'sources', 'perspectives', 'bbox', 'division_ids'"
LSIB_LINE_TYPE = """CASE WHEN label LIKE '%Line of Control%' THEN 'separation'
    WHEN status = 'Special Line' THEN 'special'
    WHEN status = 'Other Line of International Separation' THEN 'armistice'
    ELSE 'international' END AS line_type"""


def _copy(conn: DuckDBPyConnection, query: str, name: str) -> None:
    write_parquet(conn, query, prepare_dir / f"{name}.parquet")


def _strip_stars(s: str) -> str:
    return re.sub(r"\s*\*+$", "", s)


def gaul(conn: DuckDBPyConnection) -> None:
    """Copy GAUL 2025 L0, one entity per code, and derive its lines."""
    path = next((download_dir / "gaul").glob("*.shp"))
    conn.execute(f"CREATE TABLE gaul_shp AS SELECT * FROM ST_Read('{path}')")
    repeated = conn.execute("""--sql
        SELECT list(GAUL0_CODE) FROM (
            SELECT GAUL0_CODE FROM gaul_shp GROUP BY ALL HAVING count(*) > 1)
    """).fetchall()[0][0]
    if repeated:
        msg = f"GAUL0_CODE repeats: {repeated}"
        raise ValueError(msg)
    _copy(
        conn,
        """--sql
        SELECT GAUL0_CODE::INTEGER::VARCHAR AS gaul_id,
               GAUL0_CODE::INTEGER AS GAUL0_CODE, ISO3_CODE, MAP_CODE, GAUL0_NAME,
               ST_Multi(ST_CollectionExtract(ST_MakeValid(geom), 3)) AS geometry
        FROM gaul_shp ORDER BY GAUL0_CODE
        """,
        "gaul_l0",
    )
    _shared_lines(conn, "gaul", "gaul_l0", "ISO3_CODE", "GAUL0_NAME")


def _shared_lines(
    conn: DuckDBPyConnection, source: str, polygons: str, code: str, name: str
) -> None:
    """Derive ``source``'s boundary lines from edges its neighbouring polygons share."""
    path = prepare_dir / f"{polygons}.parquet"
    sid = f"{source}_id"
    conn.execute(f"""--sql
        CREATE OR REPLACE TEMP TABLE boundary AS
        SELECT {sid} AS id, {code} AS code, {name} AS name,
               ST_Boundary(geometry) AS boundary,
               ST_XMin(geometry) AS xmin, ST_YMin(geometry) AS ymin,
               ST_XMax(geometry) AS xmax, ST_YMax(geometry) AS ymax
        FROM read_parquet('{path}')
    """)
    conn.execute("""--sql
        CREATE OR REPLACE TEMP TABLE pairs AS
        SELECT a.id AS id_1, b.id AS id_2
        FROM boundary a JOIN boundary b ON a.id < b.id
         AND a.xmin <= b.xmax AND b.xmin <= a.xmax
         AND a.ymin <= b.ymax AND b.ymin <= a.ymax
    """)
    _copy(
        conn,
        f"""--sql
        SELECT * FROM (
            SELECT a.id AS {sid}_1, a.code AS iso3_1, a.name AS name_1,
                   b.id AS {sid}_2, b.code AS iso3_2, b.name AS name_2,
                   ST_LineMerge(ST_CollectionExtract(
                       ST_Intersection(a.boundary, b.boundary), 2)) AS geometry
            FROM pairs p
            JOIN boundary a ON a.id = p.id_1
            JOIN boundary b ON b.id = p.id_2
        )
        WHERE NOT ST_IsEmpty(geometry)
        ORDER BY {sid}_1, {sid}_2
        """,
        f"{source}_lines",
    )


def wb(conn: DuckDBPyConnection) -> None:
    """Copy World Bank ADM0 polygons, NDLSA included, and derive their lines."""
    path = download_dir / "wb/adm0_all_layers.parquet"
    # NDLSA rows have no ADM0CD_c, and Jammu and Kashmir appears once per sovereign.
    _copy(
        conn,
        f"""--sql
        SELECT coalesce(ADM0CD_c, NAM_0 || coalesce('-' || SOV_ISO_A3, '')) AS wb_id,
               * EXCLUDE geometry, geometry
        FROM (SELECT * REPLACE (regexp_replace(NAM_0, '^\\s+|\\s+$', '', 'g') AS NAM_0)
              FROM read_parquet('{path}'))
        ORDER BY wb_id
        """,
        "wb_polygons",
    )
    _shared_lines(conn, "wb", "wb_polygons", "ISO_A3", "NAM_0")


def _gpkg(
    conn: DuckDBPyConnection, path: Path, where: str, name: str, extra: str = ""
) -> None:
    """Copy the one GeoPackage layer whose name matches ``where``, plus ``extra``."""
    layer = conn.execute(f"""--sql
        SELECT name FROM (
            SELECT UNNEST(layers).name AS name FROM ST_Read_Meta('{path}')
        )
        WHERE {where}
    """).fetchall()[0][0]
    _copy(
        conn,
        f"""--sql
        SELECT * EXCLUDE (fid, geom){extra}, geom AS geometry
        FROM ST_Read('{path}', layer='{layer}')
        """,
        name,
    )


def lsib(conn: DuckDBPyConnection) -> None:
    """Copy LSIB boundary lines."""
    path = download_dir / "lsib/LSIB.gpkg"
    where = "starts_with(name, 'Department of State LSIB')"
    _gpkg(conn, path, where, "lsib_lines", f", {LSIB_LINE_TYPE}")


def wp(conn: DuckDBPyConnection) -> None:
    """Copy State Department World Polygons (full resolution layer)."""
    path = next((download_dir / "wp").rglob("WorldPolygons*.gpkg"))
    _gpkg(conn, path, "regexp_full_match(name, 'DoS_WP_\\d+_\\d+')", "wp_polygons")


def _reefs(conn: DuckDBPyConnection) -> None:
    """Build table ``reefs`` from the Overpass features in ``reefs.json``."""
    path = download_dir / "osm/reefs.json"
    rows = [
        (
            e["type"],
            e["id"],
            [
                "LINESTRING("
                + ", ".join(f"{p['lon']} {p['lat']}" for p in ring["geometry"])
                + ")"
                for ring in ([e] if e["type"] == "way" else e["members"])
            ],
        )
        for e in json.loads(path.read_text())["elements"]
    ]
    conn.execute(
        "CREATE TABLE reef_rings (osm_type VARCHAR, osm_id BIGINT, rings VARCHAR[])"
    )
    conn.executemany("INSERT INTO reef_rings VALUES (?, ?, ?)", rows)
    conn.execute("""--sql
        CREATE TABLE reefs AS
        SELECT osm_type, osm_id, ST_BuildArea(ST_Collect(
            list_transform(rings, lambda x: ST_GeomFromText(x)))) AS geom
        FROM reef_rings
    """)


def osm(conn: DuckDBPyConnection) -> None:
    """Copy OSM land polygons, with the reefs OSM leaves out of its land."""
    path = next((download_dir / "osm").rglob("land_polygons.shp"))
    conn.execute(f"CREATE TABLE osm_shp AS SELECT geom FROM ST_Read('{path}')")
    _reefs(conn)
    touching = conn.execute("""--sql
        SELECT list(r.osm_type || ' ' || r.osm_id) FROM reefs r JOIN osm_shp l
          ON ST_Intersects(r.geom, l.geom)""").fetchall()[0][0]
    if touching:
        msg = f"OSM reefs intersect OSM land: {touching}"
        raise ValueError(msg)
    _copy(
        conn,
        """SELECT row_number() OVER () AS fid, geom AS geometry FROM (
            SELECT geom FROM osm_shp UNION ALL SELECT geom FROM reefs)""",
        "osm_land",
    )


def _landmasses(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Return ``(id, group)`` for each piece in ``pairs``, grouped by touching."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[find(a)] = find(b)
    return [(x, find(x)) for x in parent]


def s2coast(conn: DuckDBPyConnection) -> None:
    """Copy S2Coast land with the pieces its 10° blocks split merged per landmass."""
    path = download_dir / "s2coast/land.parquet"
    conn.execute(f"""--sql
        CREATE TABLE s2_land AS
        SELECT row_number() OVER () AS id, geom, ST_XMin(geom) AS x0,
               ST_XMax(geom) AS x1, ST_YMin(geom) AS y0, ST_YMax(geom) AS y1
        FROM read_parquet('{path}');
        CREATE TABLE s2_edge AS FROM s2_land
        WHERE x0 % {S2COAST_BLOCK} = 0 OR x1 % {S2COAST_BLOCK} = 0
           OR y0 % {S2COAST_BLOCK} = 0 OR y1 % {S2COAST_BLOCK} = 0
           OR floor(x0 / {S2COAST_BLOCK}) < ceil(x1 / {S2COAST_BLOCK}) - 1
           OR floor(y0 / {S2COAST_BLOCK}) < ceil(y1 / {S2COAST_BLOCK}) - 1
    """)
    pairs = conn.execute("""--sql
        SELECT a.id, b.id FROM s2_edge a JOIN s2_edge b
          ON a.id < b.id AND a.x0 <= b.x1 AND b.x0 <= a.x1
         AND a.y0 <= b.y1 AND b.y0 <= a.y1
        WHERE ST_Intersects(a.geom, b.geom)
    """).fetchall()
    conn.execute("CREATE TABLE s2_group (id BIGINT, grp BIGINT)")
    conn.executemany("INSERT INTO s2_group VALUES (?, ?)", _landmasses(pairs))
    _copy(
        conn,
        """--sql
        SELECT row_number() OVER (ORDER BY id) AS fid, geom AS geometry FROM (
            SELECT id, geom FROM s2_land ANTI JOIN s2_group USING (id)
            UNION ALL
            SELECT min(id), ST_CoverageUnion_Agg(geom)
            FROM s2_land JOIN s2_group USING (id) GROUP BY grp)
        """,
        "s2coast_land",
    )


def _key(name: str) -> str:
    """Match UNTERM names ("Sudan (the)", "Côte d'Ivoire") to M49 names."""
    name = _strip_stars(name.strip())
    name = re.sub(r"\s*\((the|The)\)$", "", name)
    return name.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'").strip().lower()


M49_COLUMNS = (
    "Region Name",
    "Sub-region Name",
    "Intermediate Region Name",
    "Country or Area",
    "M49 Code",
    "ISO-alpha2 Code",
    "ISO-alpha3 Code",
)


def _m49_rows() -> list[dict[str, str]]:
    """Rows of the UNSD M49 overview table, keyed by its header names."""
    page = (download_dir / "ref/m49.html").read_text(encoding="utf-8")
    start = page.find('id="ENG_Overview"')
    if start < 0:
        msg = "M49 page has no ENG_Overview table"
        raise ValueError(msg)
    table = re.sub(
        r"<!--.*?-->", "", page[start : page.find("</table>", start)], flags=re.DOTALL
    )
    head, *body = [
        [
            html.unescape(re.sub("<[^>]+>", "", td)).strip()
            for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.DOTALL)
        ]
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.DOTALL)
    ]
    if missing := [c for c in M49_COLUMNS if c not in head]:
        msg = f"M49 table lacks columns: {missing}"
        raise ValueError(msg)
    rows = [
        dict(zip(head, cells, strict=True)) for cells in body if len(cells) == len(head)
    ]
    return [r for r in rows if r["M49 Code"].isdigit()]


def ref(conn: DuckDBPyConnection) -> None:
    """Join UNTERM names to M49 codes and regions, one row per M49 area."""
    conn.execute("INSTALL excel; LOAD excel")
    unterm = conn.execute(f"""--sql
        SELECT * FROM read_xlsx('{download_dir / "ref/unterm.xlsx"}', all_varchar=true)
        WHERE "English short" IS NOT NULL
    """).fetchall()
    cols = [d[0].strip() for d in conn.description]
    by_key = {
        _key(r[cols.index("English short")]): dict(zip(cols, r, strict=True))
        for r in unterm
    }
    out, used = [], set()
    for m in _m49_rows():
        u = by_key.get(_key(m["Country or Area"]))
        if u:
            used.add(_key(m["Country or Area"]))
        short = u["English short"] if u else ""
        stars = len(short.strip()) - len(short.strip().rstrip("*"))
        clean = {k: _strip_stars((v or "").strip()) for k, v in (u or {}).items()}
        out.append(
            {
                "iso3": m["ISO-alpha3 Code"],
                "iso2": m["ISO-alpha2 Code"],
                "m49": m["M49 Code"],
                "name_m49": m["Country or Area"],
                "un_status": UNTERM_STATUS[stars] if u else "Other area",
                **{
                    f"name_{lang[:2].lower()}_{form}": clean.get(f"{lang} {form}", "")
                    for lang in UNTERM_LANGS
                    for form in ("short", "formal")
                },
                "region": m["Region Name"],
                "subregion": m["Sub-region Name"],
                "intermediate_region": m["Intermediate Region Name"],
            }
        )
    missing = sorted(set(by_key) - used)
    if missing:
        msg = f"UNTERM names with no M49 match: {missing}"
        raise ValueError(msg)
    conn.execute(
        "CREATE TABLE ref (" + ", ".join(f'"{c}" VARCHAR' for c in out[0]) + ")"
    )
    conn.executemany(
        f"INSERT INTO ref VALUES ({', '.join('?' * len(out[0]))})",
        [list(r.values()) for r in out],
    )
    write_parquet(
        conn, "SELECT * FROM ref ORDER BY iso3", prepare_dir / "ref.parquet", geo=False
    )


def ungeodata(conn: DuckDBPyConnection) -> None:
    """Copy UN Geodata 2025 1M country polygons and international lines."""
    status = " ".join(f"WHEN {k} THEN '{v}'" for k, v in UNGEODATA_STATUS.items())
    line_type = " ".join(f"WHEN {k} THEN '{v}'" for k, v in UNGEODATA_LINE_TYPE.items())
    # bdytyp 0 is coastline, 6 and 7 subnational, 99 other.
    for layer, name, extra, where in (
        (
            "bnda_cty",
            "ungeodata_polygons",
            f", CASE stscod {status} END AS status_label",
            "true",
        ),
        (
            "bndl",
            "ungeodata_lines",
            f", CASE bdytyp {line_type} ELSE 'international' END AS line_type",
            "bdytyp IN (1, 2, 3, 4, 8, 9)",
        ),
    ):
        path = download_dir / f"ungeodata/{layer}.geojson"
        if not path.exists():
            msg = f"{path} missing; run download --only ungeodata (AGS_TOKEN in .env)"
            raise FileNotFoundError(msg)
        _copy(
            conn,
            f"SELECT COLUMNS(lambda c: c NOT IN ({UNGEODATA_DROP})){extra}, "
            f"ST_Multi(geom) AS geometry FROM ST_Read('{path}') WHERE {where}",
            name,
        )


def fieldmaps(conn: DuckDBPyConnection) -> None:
    """Copy the published fieldmaps humanitarian polygons and lines."""
    for path in sorted((download_dir / "fieldmaps").glob("*.parquet")):
        # Published lines are two-point segments, which tiling drops at low zoom.
        lines = path.stem == "lines"
        merge = (
            " REPLACE (ST_Multi(ST_LineMerge(geometry)) AS geometry)" if lines else ""
        )
        _copy(
            conn,
            f"SELECT *{merge} FROM read_parquet('{path}')",
            f"fieldmaps_{path.stem}",
        )


def overture(conn: DuckDBPyConnection) -> None:
    """Copy the published Overture country and dependency polygons and lines."""
    folder = download_dir / "overture"
    _copy(
        conn,
        f"SELECT * FROM read_parquet('{folder / 'polygons.parquet'}')",
        "overture_polygons",
    )
    _copy(
        conn,
        f"SELECT COLUMNS(lambda c: c NOT IN ({OVERTURE_DROP})) "
        f"FROM read_parquet('{folder / 'lines.parquet'}')",
        "overture_lines",
    )


# Each source's function, its input folder and the layers it writes.
SOURCES: tuple[tuple[Callable, Path, tuple[str, ...]], ...] = (
    (ref, download_dir / "ref", ("ref",)),
    (gaul, download_dir / "gaul", ("gaul_l0", "gaul_lines")),
    (lsib, download_dir / "lsib", ("lsib_lines",)),
    (wp, download_dir / "wp", ("wp_polygons",)),
    (osm, download_dir / "osm", ("osm_land",)),
    (s2coast, download_dir / "s2coast", ("s2coast_land",)),
    (ungeodata, download_dir / "ungeodata", ("ungeodata_polygons", "ungeodata_lines")),
    (fieldmaps, download_dir / "fieldmaps", ("fieldmaps_polygons", "fieldmaps_lines")),
    (overture, download_dir / "overture", ("overture_polygons", "overture_lines")),
    (wb, download_dir / "wb", ("wb_polygons", "wb_lines")),
)


def _inputs(folder: Path) -> list[Path]:
    """Return this module and the data files in ``folder``, without its ``.date``."""
    files = (p for p in folder.rglob("*") if p.is_file() and p.name != ".date")
    return [Path(__file__), *sorted(files)]


def main() -> None:
    """Prepare each source whose inputs changed, or exactly ``--only``, in parallel."""
    parser = ArgumentParser()
    parser.add_argument("--only", nargs="+")
    args, _ = parser.parse_known_args()
    known = {fn.__name__ for fn, _, _ in SOURCES}
    if args.only and (unknown := set(args.only) - known):
        msg = f"unknown sources: {sorted(unknown)}"
        raise ValueError(msg)
    prepare_dir.mkdir(parents=True, exist_ok=True)
    conn = open_db()
    stale = [
        (fn, _inputs(folder))
        for fn, folder, names in SOURCES
        if (
            fn.__name__ in args.only
            if args.only
            else not fresh(
                f"prepare/{fn.__name__}",
                _inputs(folder),
                [prepare_dir / f"{name}.parquet" for name in names],
            )
        )
    ]
    with ThreadPoolExecutor(THREADS) as pool:
        list(pool.map(lambda job: job[0](conn.cursor()), stale))
    for fn, inputs in stale:
        record(f"prepare/{fn.__name__}", inputs)
