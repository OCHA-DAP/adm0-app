"""Build each source's Voronoi cells with topo-tools edge-extend, or copy its own."""

import os
import sys
from argparse import ArgumentParser
from logging import getLogger
from pathlib import Path
from shutil import copy2
from subprocess import run

from dotenv import load_dotenv

from .config import (
    fresh,
    layers,
    open_db,
    prepare_dir,
    record,
    root,
    tmp_dir,
    write_parquet,
)

logger = getLogger(__name__)

extend_dir = tmp_dir / "extend"
TOPO_TOOLS = Path(sys.executable).parent / "topo-tools"
# Sources whose own Voronoi cells, set in .env, replace edge-extend.
LOCAL_CELLS = {"fieldmaps": "FIELDMAPS_VORONOI_PATH"}


def _polygons(layer: dict) -> Path:
    """Return the prepared polygon file of ``layer``'s source."""
    polygon = next(
        lyr["id"]
        for lyr in layers()
        if lyr["source"] == layer["source"] and lyr["kind"] == "polygon"
    )
    return prepare_dir / f"{polygon}.parquet"


def _local_cells(layer: dict) -> Path | None:
    """Copy the Voronoi file set in .env for ``layer``'s source into tmp, if any."""
    if not (variable := LOCAL_CELLS.get(layer["source"])):
        return None
    load_dotenv(root / ".env")
    if not (value := os.getenv(variable)):
        msg = f"{variable} missing; add its path to .env"
        raise ValueError(msg)
    extend_dir.mkdir(parents=True, exist_ok=True)
    return Path(copy2(Path(value).expanduser(), extend_dir / f"{layer['id']}.local"))


def extend(layer: dict) -> None:
    """Write ``layer``'s Voronoi cells from its source's polygon layer."""
    polygons = _polygons(layer)
    out = prepare_dir / f"{layer['id']}.parquet"
    if cells := _local_cells(layer):
        logger.info("%s: copying %s", layer["id"], cells)
        write_parquet(open_db(), f"SELECT * FROM read_parquet('{cells}')", out)
        record(f"extend/{layer['id']}", [polygons, cells])
        return
    extend_dir.mkdir(parents=True, exist_ok=True)
    raw = extend_dir / f"{layer['id']}.parquet"
    logger.info("%s: extending %s", layer["id"], polygons.stem)
    run(
        [TOPO_TOOLS, "edge-extend", polygons, raw],
        check=True,
    )
    write_parquet(
        open_db(),
        f"SELECT * FROM read_parquet('{raw}')",
        out,
    )
    raw.unlink()
    record(f"extend/{layer['id']}", [polygons])


def main() -> None:
    """Extend each source whose polygons changed, or exactly those in ``--source``."""
    parser = ArgumentParser()
    parser.add_argument("--source", nargs="+")
    args, _ = parser.parse_known_args()
    for layer in (lyr for lyr in layers() if lyr["kind"] == "voronoi"):
        if args.source:
            if layer["source"] in args.source:
                extend(layer)
        elif fresh(
            f"extend/{layer['id']}",
            [_polygons(layer), *filter(None, [_local_cells(layer)])],
            [prepare_dir / f"{layer['id']}.parquet"],
        ):
            logger.info("%s: unchanged", layer["id"])
        else:
            extend(layer)
