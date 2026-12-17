"""Make one unit per World Bank row, with its columns as served."""

from logging import getLogger
from pathlib import Path

from pipeline.build.common import connect, data, finish, unchanged
from pipeline.config import write_parquet

logger = getLogger(__name__)

WB_COLUMNS = "ADM0CD_c, WB_A3, ISO_A3, NAM_0, WB_STATUS, SOV_ISO_A3"


def main() -> None:
    """Write ``units``: ``unit_id``, ``wb_id``, ``iso3`` and the World Bank columns."""
    source = Path(data("01", "wb_polygons"))
    inputs = [Path(__file__), source]
    if all(unchanged("05", p) for p in inputs):
        logger.info("stage 05: inputs unchanged")
        return
    conn = connect()
    write_parquet(
        conn,
        f"""--sql
        SELECT substr(md5(wb_id), 1, 12) AS unit_id, wb_id,
               NULL::VARCHAR AS entity, upper(ISO_A3) AS iso3, {WB_COLUMNS},
               ST_Multi(ST_CollectionExtract(ST_MakeValid(geometry), 3)) AS geometry
        FROM '{source}' ORDER BY wb_id""",
        Path(data("05", "units")),
    )
    finish(conn, "05", inputs)
