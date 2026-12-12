"""Archive ownership for the global index daily dataset."""

from functools import partial

from empire.features.commodity import dataset as yearly
from empire.features.repo_market import contract
from empire.features.repo_market.contract import KEYS, TABLES

__all__ = ["KEYS", "TABLES"]
DATASETS = {contract.DATASET}
FINGERPRINT_NAMESPACE = "yuanhang_repo_market_daily_v1"
FINGERPRINT_VERSION = yearly.FINGERPRINT_VERSION
normalize = partial(yearly.normalize, market=contract)
write = partial(yearly.write, market=contract)
sql_rows = partial(yearly.sql_rows, market=contract)
canonical_payload = yearly.canonical_payload
fingerprint_plan = partial(yearly.fingerprint_plan, namespace=FINGERPRINT_NAMESPACE)
fingerprint_subset = yearly.fingerprint_subset
archive_state = yearly.archive_state
