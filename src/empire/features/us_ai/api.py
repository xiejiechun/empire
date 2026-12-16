"""Public instrument identities for domestic observation consumers."""

import zlib

from sqlalchemy import bindparam, text

from .contract import PRODUCTS, cutoff, identity
from .minutes import unpack

__all__ = ["PRODUCTS", "cutoff", "identity", "read_session_minutes"]


def read_session_minutes(conn, day, symbols):
    """Read one archived regular session for the requested core instruments."""
    codes = {identity(symbol): symbol for symbol in symbols}
    if not codes or not day:
        return {}
    query = text(
        "SELECT unified_code,frames,content_hash FROM us_ai_minute_day "
        "WHERE trade_date=:day AND unified_code IN :codes AND frame_count=391"
    ).bindparams(bindparam("codes", expanding=True))
    result = {}
    for code, block, digest in conn.execute(query, dict(day=day, codes=list(codes))):
        try:
            result[codes[code]] = unpack(block, digest)
        except (ValueError, zlib.error):
            # A damaged minute block must not suppress verified daily quotes.
            continue
    return result
