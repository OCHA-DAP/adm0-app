"""Write the World Bank ADM0 output with the Bank's columns as served."""

from logging import getLogger
from pathlib import Path

from pipeline.build.common import connect, data, finish, unchanged
from pipeline.config import write_parquet

from ._05_units import WB_COLUMNS

logger = getLogger(__name__)


def main() -> None:
    """Write ``adm0``: the World Bank columns, plus ``added_code`` on added rows."""
    source = Path(data("08", "adm0"))
    inputs = [Path(__file__), source]
    if all(unchanged("09", p) for p in inputs):
        logger.info("stage 09: inputs unchanged")
        return
    conn = connect()
    write_parquet(
        conn,
        f"""--sql
        SELECT {WB_COLUMNS}, added_code, geometry FROM '{source}'
        ORDER BY ADM0CD_c NULLS LAST, NAM_0""",
        Path(data("09", "adm0")),
    )
    finish(conn, "09", inputs)
