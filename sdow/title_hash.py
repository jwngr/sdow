"""SQLite title index key matching the ASCII-only NOCASE collation."""
import zlib


def title_hash(title):
    value = zlib.crc32(title.encode('utf-8').lower())
    return value if value < 2**31 else value - 2**32


def register_title_hash(connection):
    connection.create_function('title_hash', 1, title_hash, deterministic=True)
