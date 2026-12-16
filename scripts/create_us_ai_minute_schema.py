"""Explicit offline creation of the verified US equity minute table."""
import argparse
import asyncio

from create_fx_schema import run

from empire.features.us_ai.minute_dataset import TABLES

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--report')
    parser.add_argument('--apply', action='store_true')
    asyncio.run(run(parser.parse_args(), TABLES, read_timeout=300))
