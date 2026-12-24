#!/usr/bin/env python3
"""Build a deduplicated directed graph from modern MediaWiki SQL dumps.

The stream mode stores joins in SQLite with a bounded cache. The legacy mode
models the original scripts' in-memory lookups and external edge sort.
"""
import argparse
import gzip
import mmap
import os
import re
import resource
import sqlite3
import struct
import subprocess
from pathlib import Path

ROW = re.compile(rb"\((?:'(?:\\.|[^'\\])*'|[^()'])*\)")
FIELD = re.compile(rb"'(?:\\.|[^'\\])*'|[^,]+")
ESCAPE = re.compile(rb"\\(.)", re.S)
ESCAPES = {ord('0'): b'\x00', ord('n'): b'\n', ord('r'): b'\r', ord('t'): b'\t', ord('b'): b'\b', ord('Z'): b'\x1a'}
SCHEMAS = {
    'page': (b'page_id', b'page_namespace', b'page_title', b'page_is_redirect'),
    'redirect': (b'rd_from', b'rd_namespace', b'rd_title', b'rd_interwiki'),
    'linktarget': (b'lt_id', b'lt_namespace', b'lt_title'),
    'pagelinks': (b'pl_from', b'pl_from_namespace', b'pl_target_id'),
}


def fields(row):
    content = row[1:-1]
    position = 0
    first = True
    for match in FIELD.finditer(content):
        separator = content[position:match.start()]
        if separator != (b'' if first else b','):
            raise ValueError('Malformed SQL tuple')
        first = False
        position = match.end()
        field = match.group()
        if field.startswith(b"'"):
            yield ESCAPE.sub(lambda m: ESCAPES.get(m.group(1)[0], m.group(1)), field[1:-1])
        elif field == b'NULL':
            yield None
        else:
            yield field
    if first or position != len(content):
        raise ValueError('Malformed SQL tuple')


def rows(path):
    with gzip.open(path, 'rb') as src:
        in_values = False
        in_schema = False
        columns = []
        expected = SCHEMAS[path.name.split('.')[0]]
        for line in src:
            if line.startswith(b'CREATE TABLE '):
                in_schema = True
                columns = []
                continue
            if in_schema:
                if line.startswith(b'  `'):
                    columns.append(line.split(b'`', 2)[1])
                elif line.startswith(b')'):
                    in_schema = False
                continue
            if line.startswith(b'INSERT INTO '):
                if tuple(columns[:len(expected)]) != expected:
                    raise ValueError(f'Unexpected schema in {path}: {columns}')
                in_values = True
            if in_values:
                values = line.split(b'VALUES', 1)[1] if line.startswith(b'INSERT INTO ') else line
                position = 0
                for match in ROW.finditer(values):
                    if values[position:match.start()].strip(b',; \t\r\n'):
                        raise ValueError(f'Malformed SQL values in {path}')
                    yield list(fields(match.group()))
                    position = match.end()
                if values[position:].strip(b',; \t\r\n'):
                    raise ValueError(f'Malformed SQL values in {path}')
                if line.rstrip().endswith(b';'): in_values = False


def finish(raw, work):
    env = dict(os.environ, LC_ALL='C')
    with (work / 'edges.tsv').open('wb') as dest:
        subprocess.run(['sort', '-u', '-S', '64M', '-T', str(work), str(raw)], stdout=dest, env=env, check=True)
    raw.unlink()


def legacy(src, work):
    # Python 3 reproduction of the original lookup rules, including its
    # interwiki handling. Keep this mode as a comparison baseline.
    pages = {r[2]: int(r[0]) for r in rows(src / 'page.sql.gz') if r[1] == b'0'}
    ids = set(pages.values())
    if not pages: raise ValueError('No namespace-zero pages found; check dump format')
    direct = {}
    for r in rows(src / 'redirect.sql.gz'):
        if r[1] == b'0' and int(r[0]) in ids and r[2] in pages:
            direct[int(r[0])] = pages[r[2]]
    redirects = resolve(direct)
    with (work / 'redirects.tsv').open('w') as f:
        for a, b in sorted(redirects.items()): f.write(f'{a}\t{b}\n')
    targets = {int(r[0]): pages[r[2]] for r in rows(src / 'linktarget.sql.gz') if r[1] == b'0' and r[2] in pages}
    raw = work / 'raw.tsv'
    with raw.open('w', buffering=1024*1024) as f:
        for r in rows(src / 'pagelinks.sql.gz'):
            if r[1] != b'0': continue
            source, target = int(r[0]), targets.get(int(r[2]))
            if source not in ids or target is None: continue
            source = redirects.get(source, source)
            if source != target:
                target = redirects.get(target, target)
                f.write(f'{source}\t{target}\n')
    finish(raw, work)


def resolve(direct):
    result = {}
    for source, target in direct.items():
        start, steps = target, 0
        while target in direct:
            target = direct[target]
            steps += 1
            if target == start or steps > 100:
                target = None
                break
        if target is not None: result[source] = target
    return result


def stream(src, work, optimized=False, prepare_only=False, binary_edges=False):
    print('Indexing pages', flush=True)
    conn = sqlite3.connect(work / 'stage.sqlite')
    conn.executescript('PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=FILE; PRAGMA cache_size=-32768; CREATE TABLE pages(id INTEGER PRIMARY KEY, title BLOB UNIQUE, is_redirect INTEGER NOT NULL); CREATE TABLE target(id INTEGER PRIMARY KEY, page INTEGER); CREATE TABLE direct(src INTEGER PRIMARY KEY, dst INTEGER); CREATE TABLE redirects(src INTEGER PRIMARY KEY, dst INTEGER); CREATE TABLE excluded_redirects(id INTEGER PRIMARY KEY);')
    conn.executemany('INSERT INTO pages VALUES (?,?,?)', ((int(r[0]), r[2], int(r[3])) for r in rows(src / 'page.sql.gz') if r[1] == b'0'))
    if not conn.execute('SELECT 1 FROM pages LIMIT 1').fetchone(): raise ValueError('No namespace-zero pages found; check dump format')
    # The target table maps compact linktarget IDs to existing page IDs on disk.
    print('Indexing link targets', flush=True)
    find_page = conn.cursor()
    def targets():
        for r in rows(src / 'linktarget.sql.gz'):
            if r[1] != b'0': continue
            found = find_page.execute('SELECT id FROM pages WHERE title=?', (r[2],)).fetchone()
            if found: yield int(r[0]), found[0]
    conn.executemany('INSERT INTO target VALUES (?,?)', targets())
    print('Resolving redirects', flush=True)
    def directs():
        for r in rows(src / 'redirect.sql.gz'):
            if len(r) < 4:
                raise ValueError('Redirect row is missing rd_interwiki')
            if r[1] != b'0': continue
            if r[3] not in (None, b''):
                # A same-titled local page is not the external destination.
                conn.execute('INSERT OR IGNORE INTO excluded_redirects SELECT id FROM pages WHERE id=?', (int(r[0]),))
                continue
            found = find_page.execute('SELECT id FROM pages WHERE title=?', (r[2],)).fetchone()
            if found and find_page.execute('SELECT 1 FROM pages WHERE id=?', (int(r[0]),)).fetchone():
                yield int(r[0]), found[0]
    conn.executemany('INSERT INTO direct VALUES (?,?)', directs())
    # Exclude every local redirect that eventually reaches an interwiki page,
    # including chains longer than the normal resolution limit. UNION prevents
    # cycles from looping, and the temporary index keeps the traversal on disk.
    has_interwiki = conn.execute('SELECT 1 FROM excluded_redirects LIMIT 1').fetchone() is not None
    if has_interwiki:
        conn.execute('CREATE INDEX direct_dst_index ON direct(dst)')
        conn.execute('''WITH RECURSIVE excluded(id) AS (
                          SELECT id FROM excluded_redirects
                          UNION
                          SELECT d.src FROM direct d JOIN excluded e ON d.dst=e.id
                        )
                        INSERT OR IGNORE INTO excluded_redirects SELECT id FROM excluded''')
        conn.execute('DROP INDEX direct_dst_index')
    # Redirect table is small relative to the graph; keep chain traversal on disk.
    lookup = conn.cursor()
    def resolved():
        query = 'SELECT src,dst FROM direct ORDER BY src'
        if has_interwiki:
            query = '''SELECT d.src,d.dst FROM direct d
                        WHERE NOT EXISTS (SELECT 1 FROM excluded_redirects e WHERE e.id=d.src)
                        ORDER BY d.src'''
        for source, initial in conn.execute(query):
            target, steps = initial, 0
            while True:
                nxt = lookup.execute('SELECT dst FROM direct WHERE src=?', (target,)).fetchone()
                if not nxt: break
                target = nxt[0]; steps += 1
                if target == initial or steps > 100:
                    target = None; break
            if target is not None:
                yield source, target
    conn.executemany('INSERT INTO redirects VALUES (?,?)', resolved())
    with (work / 'redirects.tsv').open('w') as f:
        for a,b in conn.execute('SELECT src,dst FROM redirects ORDER BY src'): f.write(f'{a}\t{b}\n')
    conn.commit()
    if prepare_only:
        conn.close()
        return
    if optimized:
        return stream_fast_links(conn, src, work, binary_edges=binary_edges)
    # Stream link rows in batches, joining each batch against indexed disk tables.
    conn.execute('CREATE TEMP TABLE batch(src INTEGER, target INTEGER)')
    raw = work / 'raw.tsv'
    with raw.open('w', buffering=1024*1024) as out:
        batch = []
        def flush():
            conn.executemany('INSERT INTO batch VALUES (?,?)', batch)
            query = '''SELECT COALESCE(rs.dst,b.src), t.page, COALESCE(rt.dst,t.page)
                       FROM batch b JOIN pages p ON p.id=b.src
                       JOIN target t ON t.id=b.target
                       LEFT JOIN redirects rs ON rs.src=b.src
                       LEFT JOIN redirects rt ON rt.src=t.page'''
            if has_interwiki:
                query += ''' LEFT JOIN excluded_redirects es ON es.id=b.src
                             LEFT JOIN excluded_redirects et ON et.id=t.page
                             WHERE es.id IS NULL AND et.id IS NULL'''
            for source, original_target, target in conn.execute(query):
                if source != original_target: out.write(f'{source}\t{target}\n')
            conn.execute('DELETE FROM batch')
            batch.clear()
        for r in rows(src / 'pagelinks.sql.gz'):
            if r[1] == b'0': batch.append((int(r[0]), int(r[2])))
            if len(batch) == 50000: flush()
        if batch: flush()
    conn.close()
    finish(raw, work)


def stream_fast_links(conn, src, work, binary_edges=False):
    """Join using sparse on-disk integer lookup arrays, piping edges to sort."""
    print('Building and sorting edges', flush=True)
    max_page = conn.execute('SELECT MAX(id) FROM pages').fetchone()[0]
    max_target = conn.execute('SELECT MAX(id) FROM target').fetchone()[0]
    if conn.execute('SELECT MIN(id) FROM pages').fetchone()[0] <= 0:
        raise ValueError('Page IDs must be positive in the lookup format')
    if max_page >= 2**32 - 1 or max_target >= 2**32 - 1:
        raise ValueError('IDs do not fit the 32-bit lookup format')
    maps = []
    for name, size in [('source.map', max_page + 1), ('original.map', max_target + 1), ('target.map', max_target + 1)]:
        f = (work / name).open('w+b')
        f.truncate(size * 4)
        maps.append((f, mmap.mmap(f.fileno(), 0)))
    source_map, original_map, target_map = [item[1] for item in maps]
    source_query = 'SELECT p.id, COALESCE(r.dst,p.id) FROM pages p LEFT JOIN redirects r ON r.src=p.id'
    target_query = 'SELECT t.id,t.page,COALESCE(r.dst,t.page) FROM target t LEFT JOIN redirects r ON r.src=t.page'
    if conn.execute('SELECT 1 FROM excluded_redirects LIMIT 1').fetchone():
        source_query += ' WHERE NOT EXISTS (SELECT 1 FROM excluded_redirects e WHERE e.id=p.id)'
        target_query += ' WHERE NOT EXISTS (SELECT 1 FROM excluded_redirects e WHERE e.id=t.page)'
    for page, final in conn.execute(source_query):
        struct.pack_into('<I', source_map, page * 4, final)
    for target, page, final in conn.execute(target_query):
        struct.pack_into('<I', original_map, target * 4, page)
        struct.pack_into('<I', target_map, target * 4, final)
    conn.close()
    # Validate the schema before reopening the file for a faster numeric parser.
    next(rows(src / 'pagelinks.sql.gz'), None)
    numeric = re.compile(rb'\((\d+),(-?\d+),(\d+)\)')
    edge_path = work / ('edges.bin' if binary_edges else 'edges.tsv')
    with edge_path.open('wb') as out:
        if binary_edges:
            from sdow.edge_sort import sort_process
            sort = sort_process(work, 'forward', subprocess.PIPE, out)
        else:
            sort = subprocess.Popen(['sort', '-u', '-S', '64M', '-T', str(work)], stdin=subprocess.PIPE, stdout=out, env=dict(os.environ, LC_ALL='C'), bufsize=1024*1024)
        try:
            in_values = False
            with gzip.open(src / 'pagelinks.sql.gz', 'rb') as inp:
                for line in inp:
                    if line.startswith(b'INSERT INTO '): in_values = True
                    if in_values:
                        values = line.split(b'VALUES', 1)[1] if line.startswith(b'INSERT INTO ') else line
                        for match in numeric.finditer(values):
                            if match[2] != b'0': continue
                            source, target = int(match[1]), int(match[3])
                            if source > max_page or target > max_target: continue
                            source = struct.unpack_from('<I', source_map, source * 4)[0]
                            original = struct.unpack_from('<I', original_map, target * 4)[0]
                            if source and original and source != original:
                                destination = struct.unpack_from('<I', target_map, target * 4)[0]
                                sort.stdin.write(struct.pack('<Q', (source << 32) | destination) if binary_edges else f'{source}\t{destination}\n'.encode())
                        if numeric.sub(b'', values).strip(b',; \t\r\n'):
                            raise ValueError('Unrecognized pagelinks row; refusing to omit data')
                        if line.rstrip().endswith(b';'): in_values = False
            sort.stdin.close()
            if sort.wait(): raise RuntimeError('edge sort failed')
        except BaseException:
            sort.stdin.close()
            sort.wait()
            raise
        finally:
            for f, mapping in maps:
                mapping.close(); f.close()
    for name in ('source.map', 'original.map', 'target.map'):
        (work / name).unlink()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['legacy', 'stream', 'fast'])
    parser.add_argument('source', type=Path)
    parser.add_argument('work', type=Path)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=False)
    if args.mode == 'legacy': legacy(args.source, args.work)
    else: stream(args.source, args.work, args.mode == 'fast')
    with (args.work / 'rss.txt').open('w') as f:
        f.write(f'{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss} {resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss}\n')


if __name__ == '__main__': main()
