"""Create the PBC tender table during explicit offline maintenance."""
import argparse
import asyncio

from create_name_change_schema import run

from empire.features.pbc_buyout.dataset import TABLE

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--report")
    parser.add_argument("--apply", action="store_true")
    asyncio.run(run(parser.parse_args(), table=TABLE))
