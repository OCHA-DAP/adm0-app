"""Snapshot the World Bank polygons, FieldMaps' cells and the land."""

from logging import getLogger
from pathlib import Path
from shutil import copy2

from pipeline.build.common import connect, data, finish, unchanged
from pipeline.config import prepare_dir, write_parquet

logger = getLogger(__name__)

SOURCES = {"wb_polygons": "wb_polygons", "fieldmaps_voronoi": "fieldmaps_voronoi"}
COPIES = {"land": "s2coast_land"}


def main() -> None:
    """Copy each source into the stage folder."""
    paths = [prepare_dir / f"{src}.parquet" for src in SOURCES.values()]
    copies = [prepare_dir / f"{src}.parquet" for src in COPIES.values()]
    inputs = [Path(__file__), *paths, *copies]
    if all(unchanged("01", p) for p in inputs):
        logger.info("stage 01: inputs unchanged")
        return
    conn = connect()
    for name, path in zip(SOURCES, paths, strict=True):
        write_parquet(conn, f"FROM '{path}'", Path(data("01", name)))
    for name, path in zip(COPIES, copies, strict=True):
        copy2(path, data("01", name))
    finish(conn, "01", inputs)
