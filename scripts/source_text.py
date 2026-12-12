"""Portable identity of repository text. Only CRLF is equivalent to LF."""
import hashlib


def text_bytes(path):
    return path.read_bytes().replace(b'\r\n', b'\n')


def matches_measurement(path, checksum):
    """Reconstruct measured bytes without rewriting historical reports."""
    if path.suffix not in {'.py', '.sql', '.json'}:
        return hashlib.sha256(path.read_bytes()).hexdigest() == checksum
    source = text_bytes(path)
    if hashlib.sha256(source).hexdigest() == checksum:
        return True
    if hashlib.sha256(source.replace(b'\n', b'\r\n')).hexdigest() == checksum:
        return True
    # Two original measurements used LF followed by a CRLF suffix. Prove
    # the original SHA-256 with exactly those line endings, including EOF.
    first_crlf = {'measure_trading_rules.py': 120, 'collection_state_unit.py': 106}.get(path.name)
    if first_crlf is None:
        return False
    lines = source.splitlines(keepends=True)
    prefix = b''.join(lines[:first_crlf - 1])
    suffix = b''.join(lines[first_crlf - 1:]).replace(b'\n', b'\r\n')
    return hashlib.sha256(prefix + suffix).hexdigest() == checksum
