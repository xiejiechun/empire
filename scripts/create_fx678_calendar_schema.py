"""Explicit additive schema maintenance for the FX678 weekly calendar."""

import argparse
import asyncio

from create_name_change_schema import run

from empire.features.fx678_calendar.dataset import TABLE, WEEKS


async def main(args):
    for table in (WEEKS, TABLE):
        await run(args, table=table)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--apply", action="store_true")
    parser.set_defaults(report=None)
    asyncio.run(main(parser.parse_args()))
