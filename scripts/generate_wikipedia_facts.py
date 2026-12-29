#!/usr/bin/env python3
"""Generate website facts from a matching packed graph and metadata database."""
import argparse
import hashlib
import heapq
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdow.packed_graph import PackedGraph


def generate(dataset):
    dataset = Path(dataset)
    graph = PackedGraph(dataset / 'graph.bin')
    try:
        with sqlite3.connect((dataset / 'metadata.sqlite').resolve().as_uri() + '?mode=ro', uri=True) as db:
            info = db.execute('SELECT nodes, edges, sha256 FROM packed_graph_info').fetchall()
            with (dataset / 'graph.bin').open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest()
            if info != [(graph.nodes, graph.edges, digest)]:
                raise ValueError('Graph and metadata do not match')
            compact = 'target_id' in {row[1] for row in db.execute('PRAGMA table_info(pages)')}
            article = 'target_id IS NULL' if compact else 'is_redirect = 0'
            total = db.execute(f'SELECT COUNT(*) FROM pages WHERE {article}').fetchone()[0]
            if not total:
                raise ValueError('Dataset has no articles')
            redirects = db.execute('SELECT COUNT(*) FROM pages WHERE target_id >= 0' if compact else 'SELECT COUNT(*) FROM redirects').fetchone()[0]
            first, last = db.execute(f'SELECT MIN(title), MAX(title) FROM pages WHERE {article}').fetchone()
            title_counts = db.execute(f'''SELECT
                SUM(LENGTH(title)=1), SUM(INSTR(title, '!')>0), SUM(INSTR(title, '?')>0),
                SUM(INSTR(title, '_')>0), SUM(INSTR(title, char(34))>0 OR INSTR(title, char(39))>0),
                SUM(SUBSTR(title, 1, 1)='!'), SUM(SUBSTR(title, 1, 1)='?')
                FROM pages WHERE {article}''').fetchone()
            longest = db.execute(f'SELECT title FROM pages WHERE {article} ORDER BY LENGTH(title) DESC, title LIMIT 1').fetchone()[0]
            longest_unspaced = db.execute(f"SELECT title FROM pages WHERE {article} AND INSTR(title, '_')=0 ORDER BY LENGTH(title) DESC, title LIMIT 3").fetchall()
            outgoing, incoming = [], []
            no_outgoing = no_incoming = isolated = 0
            for (page_id,) in db.execute(f'SELECT id FROM pages WHERE {article}'):
                out_count = graph.fetch_outgoing_links_count((page_id,))
                in_count = graph.fetch_incoming_links_count((page_id,))
                no_outgoing += out_count == 0
                no_incoming += in_count == 0
                isolated += out_count == 0 and in_count == 0
                for heap, count in ((outgoing, out_count), (incoming, in_count)):
                    item = (count, -page_id)
                    if len(heap) < 5:
                        heapq.heappush(heap, item)
                    elif item > heap[0]:
                        heapq.heapreplace(heap, item)
            pct = lambda n: round(100 * n / total, 3)
            display = lambda title: title.replace('_', ' ')
            facts = [
                f'Wikipedia contains {total:,} pages.',
                f'There are a total of {graph.edges:,} links between Wikipedia pages.',
                f'{redirects:,} local redirects resolve to Wikipedia pages.',
                f'The first Wikipedia page title in alphabetical order is "{display(first)}".',
                f'The last Wikipedia page title in alphabetical order is "{display(last)}".',
                f'{isolated:,} Wikipedia pages ({pct(isolated)}%) have no incoming or outgoing links.',
                f'{no_outgoing:,} Wikipedia pages ({pct(no_outgoing)}%) link to no other pages.',
                f'{no_incoming:,} Wikipedia pages ({pct(no_incoming)}%) have no incoming links.',
                f'At {len(longest)} characters, "{display(longest)}" is a longest Wikipedia page title.',
                f'{title_counts[0]:,} Wikipedia page titles contain a single character.',
                f'{title_counts[1]:,} Wikipedia page titles contain an exclamation mark.',
                f'{title_counts[5]:,} Wikipedia page titles start with an exclamation mark.',
                f'{title_counts[2]:,} Wikipedia page titles contain a question mark.',
                f'{title_counts[6]:,} Wikipedia page titles start with a question mark.',
                f'{title_counts[3]:,} Wikipedia page titles contain a space.',
                f'{total - title_counts[3]:,} Wikipedia page titles contain no spaces.',
                f'{title_counts[4]:,} Wikipedia page titles contain a quotation mark.',
            ]
            for (title,) in longest_unspaced:
                facts.append(f'"{title}" is a Wikipedia title without spaces, at {len(title)} characters.')
            facts.extend([
                'The "List of lists of lists" page is a list of pages that are lists of list pages on the English Wikipedia.',
                'The "Order of magnitude" page lists "yocto-" (10^-24) and "yotta-" (10^24) as magnitude prefixes.',
                'The "Names of large numbers" page contains words like "googol" (10^100) and "millinillion" (10^3003).',
                'An "Illegal prime" is a prime number that represents information whose possession or distribution is forbidden in some legal jurisdictions.',
            ])
            for heap, direction in ((outgoing, 'outgoing'), (incoming, 'incoming')):
                for count, neg_id in sorted(heap, reverse=True):
                    title = db.execute('SELECT title FROM pages WHERE id=?', (-neg_id,)).fetchone()[0]
                    facts.append(f'"{display(title)}" has {count:,} {direction} links.')
            return facts
    finally:
        graph.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', help='directory containing graph.bin and metadata.sqlite')
    parser.add_argument('--output', type=Path, help='write JSON atomically to this file (default: stdout)')
    args = parser.parse_args()
    result = json.dumps(generate(args.dataset), indent=2, ensure_ascii=False) + '\n'
    if args.output is None:
        print(result, end='')
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=args.output.parent, delete=False) as out:
            temporary = Path(out.name)
            out.write(result)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, args.output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
