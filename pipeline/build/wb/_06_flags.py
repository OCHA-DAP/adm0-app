"""Flag World Bank parts that FieldMaps gives another entity."""

import json
from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING

from pipeline.build.common import (
    KM2,
    connect,
    data,
    finish,
    stage_dir,
    unchanged,
)
from pipeline.config import prepare_dir, write_parquet

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

logger = getLogger(__name__)

DISPUTED = prepare_dir / "fieldmaps_polygons.parquet"
# Below this share of a disputed area, a row's land there is a line mismatch.
MIN_SHARE = 0.1
BOX = """[min(ST_XMin(geometry)), min(ST_YMin(geometry)),
          max(ST_XMax(geometry)), max(ST_YMax(geometry))]"""
LARGEST = """arg_max([ST_XMin(geometry), ST_YMin(geometry),
                      ST_XMax(geometry), ST_YMax(geometry)], km2)"""


def _patches(conn: DuckDBPyConnection, units: Path, cells: Path) -> None:
    """Build ``tagged``: parts FieldMaps gives another code, and disputed land."""
    conn.execute(f"""--sql
        CREATE TABLE wb AS
        SELECT wb_id, ADM0CD_c, NAM_0, iso3 FROM '{units}' WHERE iso3 IS NOT NULL;
        CREATE TABLE parts AS
        SELECT wb_id, geom, (ST_MaximumInscribedCircle(geom)).center AS point FROM (
            SELECT wb_id, unnest(ST_Dump(geometry)).geom AS geom FROM '{units}');
        CREATE TABLE cells AS
        SELECT iso3, adm0_name1, unnest(ST_Dump(ST_MakeValid(geometry))).geom AS cell
        FROM '{cells}';
        CREATE TABLE placed AS
        SELECT p.wb_id, p.geom, c.iso3, c.adm0_name1
        FROM parts p JOIN cells c ON ST_Intersects(p.point, c.cell);
        CREATE TABLE patches AS
        SELECT w.wb_id, upper(p.iso3) AS ref_code, p.adm0_name1 AS ref_name,
               {KM2.format("p.geom")} AS km2, p.geom AS geometry
        FROM placed p JOIN wb w USING (wb_id)
        WHERE p.iso3 IS NOT NULL AND upper(p.iso3) <> w.iso3;
        CREATE TABLE disputed AS
        SELECT upper(iso3) AS code, adm0_name1 AS name, geometry AS geom,
               {KM2.format("geometry")} AS km2
        FROM '{DISPUTED}' WHERE upper(iso3) LIKE 'X%';
        CREATE TABLE held AS
        SELECT u.wb_id, d.code AS ref_code, d.name AS ref_name, d.km2 AS area_km2,
               ST_CollectionExtract(ST_Intersection(u.geometry, d.geom), 3) AS geometry
        FROM '{units}' u JOIN disputed d ON ST_Intersects(u.geometry, d.geom)
        WHERE u.iso3 IS NOT NULL;
        INSERT INTO patches
        SELECT wb_id, ref_code, ref_name, km2, geometry FROM (
            SELECT *, {KM2.format("geometry")} AS km2 FROM held)
        WHERE km2 >= {MIN_SHARE} * area_km2
          AND (wb_id, ref_code) NOT IN (SELECT wb_id, ref_code FROM patches);
        CREATE TABLE tagged AS
        SELECT p.*, w.iso3, w.NAM_0, w.ADM0CD_c,
               'E-' || w.iso3 || '-' || p.ref_code AS change_id
        FROM patches p JOIN wb w USING (wb_id);
    """)


def _records(conn: DuckDBPyConnection) -> list[dict]:
    """Return one page record per island pair, as stage 05 lists its own."""
    rows = conn.execute(f"""--sql
        SELECT change_id,
               list(DISTINCT {{'un': iso3, 'un_name': NAM_0, 'gaul': ref_code,
                               'gaul_name': ref_name, 'km2': pair_km2}}),
               round(sum(km2), 3), count(*), {BOX}, {LARGEST}
        FROM (SELECT *, round(sum(km2) OVER (PARTITION BY change_id), 3) AS pair_km2
              FROM tagged)
        GROUP BY change_id ORDER BY 3 DESC
    """).fetchall()
    return [
        {
            "id": cid,
            "type": "un_error",
            "review": True,
            "keys": [],
            "km2": km2,
            "units": 0,
            "bbox": box,
            "largest_patch_bbox": largest,
            "patches": n,
            "values": sorted(values, key=lambda v: (v["un"], v["un_name"])),
        }
        for cid, values, km2, n, box, largest in rows
    ]


def main() -> None:
    """Write the flag list, the page's island layer and its change records."""
    units = Path(data("05", "units"))
    cells = Path(data("01", "fieldmaps_voronoi"))
    inputs = [Path(__file__), units, cells, DISPUTED]
    if all(unchanged("06", p) for p in inputs):
        logger.info("stage 06: inputs unchanged")
        return
    conn = connect()
    _patches(conn, units, cells)
    write_parquet(
        conn,
        """--sql
        SELECT ADM0CD_c, NAM_0, iso3 AS ISO_A3, ref_code AS other_iso3,
               any_value(ref_name) AS other_name, count(*) AS patches,
               sum(km2) AS km2,
               max(km2 * 2e6 / ST_Perimeter_Spheroid(geometry)) AS max_width_m,
               (ST_MaximumInscribedCircle(arg_max(geometry, km2))).center
                   AS geometry
        FROM tagged GROUP BY ADM0CD_c, NAM_0, iso3, ref_code
        ORDER BY km2 DESC""",
        Path(data("06", "flags")),
    )
    conn.execute(f"""--sql
        COPY (SELECT * EXCLUDE geometry, ST_X(geometry) AS lon, ST_Y(geometry) AS lat
              FROM '{data("06", "flags")}')
        TO '{Path(data("06", "flags")).with_suffix(".csv")}' (HEADER)
    """)
    write_parquet(
        conn,
        "SELECT change_id, km2, geometry FROM tagged",
        Path(data("06", "cell_islands")),
    )
    out = stage_dir("06") / "changes.json"
    out.write_text(json.dumps(_records(conn), ensure_ascii=False, indent=1) + "\n")
    finish(conn, "06", inputs)
