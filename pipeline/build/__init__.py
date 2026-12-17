"""Build the build layer: base polygons cut into units that dissolve to ADM0."""

from argparse import ArgumentParser
from importlib import import_module

from .common import BASE, STAGES, WB_OWN

DEFAULT_STAGES = tuple(s for s in STAGES if s != "00")


def main() -> None:
    """Run every stage but 00, one ``--stage``, or all ``--from`` a stage."""
    parser = ArgumentParser()
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--from", dest="start", choices=DEFAULT_STAGES)
    args, _ = parser.parse_known_args()
    rest = DEFAULT_STAGES[DEFAULT_STAGES.index(args.start or DEFAULT_STAGES[0]) :]
    for stage in [args.stage] if args.stage else rest:
        package = "pipeline.build.wb" if BASE == "wb" and stage in WB_OWN else __name__
        import_module(f"{package}._{stage}_{STAGES[stage]}").main()
