"""SQLite title index key matching the ASCII-only NOCASE collation."""
import zlib


TITLE_INDEX = 'CREATE INDEX pages_title_hash_index ON pages(title_hash(title))'


def title_hash(title):
    value = zlib.crc32(title.encode('utf-8').lower())
    return value if value < 2**31 else value - 2**32


def register_title_hash(connection):
    connection.create_function('title_hash', 1, title_hash, deterministic=True)


def require_title_index(connection):
    # A missing or partial expression index would hash every page on a cache miss.
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='pages_title_hash_index'"
    ).fetchone()
    if not row or row[0] != TITLE_INDEX:
        raise ValueError('Missing or invalid compact title index')
