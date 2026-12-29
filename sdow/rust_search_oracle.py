"""Check persistent worker protocol and reconstructed paths against an independent oracle."""
import json
import random
import struct
import subprocess
import sys
import tempfile
from array import array
from collections import deque
from pathlib import Path

if __package__:
    from .pack_graph import MAGIC, write_dense_header, write_direction
else:
    from pack_graph import MAGIC, write_dense_header, write_direction


def oracle(out, source, target):
    distances = [None] * len(out)
    distances[source] = 0
    queue = deque([source])
    while queue:
        node = queue.popleft()
        for neighbor in out[node]:
            if distances[neighbor] is None:
                distances[neighbor] = distances[node] + 1
                queue.append(neighbor)
    if distances[target] is None:
        return []

    def visit(node):
        if node == target:
            return [[node]]
        return [[node] + path for neighbor in out[node]
                if distances[neighbor] == distances[node] + 1
                and distances[neighbor] <= distances[target]
                for path in visit(neighbor)]
    return visit(source)


def run(out, directory, executables):
    n = len(out); incoming = [[] for _ in out]
    for a, row in enumerate(out):
        for b in row: incoming[b].append(a)
    graph = directory / 'graph.bin'
    with graph.open('wb') as f:
        f.write(struct.pack('<II', n, sum(map(len, out))))
        for rows in (out, incoming):
            offsets, edges = array('I', [0]), array('I')
            for row in rows:
                edges.extend(row); offsets.append(len(edges))
            if sys.byteorder != 'little': offsets.byteswap(); edges.byteswap()
            offsets.tofile(f); edges.tofile(f)
    check(out, graph, executables)
    count = sum(map(len, out))
    with graph.open('wb') as f:
        f.write(struct.pack('<8sII', MAGIC, n, count))
        for rows in (out, incoming):
            write_direction(f, n, count, ((a, b) for a, row in enumerate(rows) for b in row))
    check(out, graph, executables)
    with graph.open('wb') as f:
        pairs = ((a, b) for a, row in enumerate(out) for b in row)
        mapping, active = write_dense_header(f, n, count, pairs)
        for rows in (out, incoming):
            pairs = ((mapping[a], mapping[b]) for a, row in enumerate(rows) for b in row)
            write_direction(f, active, count, pairs)
    check(out, graph, executables)


def check(out, graph, executables):
    n = len(out)
    pairs = [(a,b) for a in range(n) for b in range(n)]
    expected = [sorted(oracle(out,a,b)) for a,b in pairs]
    for exe in executables:
        p = subprocess.Popen([exe,str(graph)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,bufsize=1)
        try:
            assert p.stdout.readline() == 'READY\n'
            for (a,b), want in zip(pairs,expected):
                p.stdin.write(f'{a} {b}\n'); p.stdin.flush()
                got = json.loads(p.stdout.readline())
                assert sorted(got) == want, (exe,out,a,b,got,want)
        finally:
            p.stdin.close(); p.wait(timeout=10); p.stdout.close()
        assert p.returncode == 0

executables = sys.argv[1:]
if not executables:
    sys.exit(f'Usage: {Path(sys.argv[0]).name} WORKER [WORKER ...]')

rng = random.Random(19673)
cases = [[[1,2],[3],[3],[]],[[],[],[]],[[0,1],[2],[1,3],[]]]
cases += [[sorted(j for j in range(9) if rng.random()<p) for _ in range(9)] for p in (.06,.12,.23,.38) for _ in range(15)]
with tempfile.TemporaryDirectory(prefix='sdow-worker-test-') as tmp:
    for out in cases: run(out,Path(tmp),executables)
print(f'Passed {len(cases)} graphs, all pairs, persistent workers: {executables}')
