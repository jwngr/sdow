"""Replay synthetic English Wikipedia searches against one local worker.

Use on a disposable test host. No HTTP requests or history writes.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sdow.packed_graph import PackedGraph
from sdow.rust_search import RustSearch

# Fixed public page IDs from enwiki-20261201, in replay order. Includes
# popular articles, long-tail pages, one unreachable pair and large results.
PAIRS = (
    (5843419, 22989), (12240, 15613), (22989, 16152929), (67143222, 70287733),
    (18831, 74139429), (15411963, 50567400), (25675557, 4269567), (604727, 42307765),
    (5843419, 4650), (15613, 67087402), (58891411, 23555512), (736, 18831),
    (9016907, 5808829), (11846, 34309233), (13919379, 29969), (3434750, 63686566),
    (75867891, 5843419), (5134, 14627), (45046256, 74415645), (37204888, 14605487),
    (69902086, 6678), (18978754, 5042916), (9808954, 3871014), (17615679, 41644485),
    (74036780, 3434750), (19931898, 37754), (22989, 23034), (80273783, 21720811),
    (54645442, 14209804), (18579021, 82205892), (7878457, 34652857), (7878457, 9226920),
    (4689264, 18978754), (48572423, 4269567), (19419850, 5134), (82393469, 64771779),
    (9228, 12537456), (18959138, 58548097), (22989, 15573), (64580203, 20358109),
)


def counters(pid):
    # The worker counters use Linux /proc fields. Other hosts still report
    # timings and path hashes so the same workload can check correctness.
    if not sys.platform.startswith('linux'):
        return {}
    proc = Path('/proc') / str(pid)
    # stat fields after pid and (comm) start at field 3, state.
    fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
    io = dict(line.split(': ') for line in (proc / 'io').read_text().splitlines())
    return {
        'minor_faults': int(fields[7]),
        'major_faults': int(fields[9]),
        'cpu_ticks': int(fields[11]) + int(fields[12]),
        'read_bytes': int(io['read_bytes']),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('graph', type=Path)
    parser.add_argument('worker', type=Path)
    parser.add_argument('--passes', type=int, default=2)
    args = parser.parse_args()
    if args.passes < 1:
        parser.error('Expected a positive number of passes')
    graph = PackedGraph(args.graph)
    try:
        if (graph.nodes, graph.edges) != (84949013, 720592175):
            parser.error('Use the enwiki-20261201 packed graph')
    finally:
        graph.close()

    worker = RustSearch(str(args.worker.resolve()), str(args.graph), graph.nodes,
                        timeout=30, max_worker_mib=256)
    try:
        process = next(iter(worker.processes))
        for iteration in range(args.passes):
            for index, (source, target) in enumerate(PAIRS):
                before = counters(process.pid)
                timings = {}
                paths = worker.search(source, target, timings=timings)
                after = counters(process.pid)
                delta = {key: after[key] - value for key, value in before.items()}
                digest = hashlib.sha256(json.dumps(paths).encode()).hexdigest()
                print(json.dumps(dict(iteration=iteration, case=index, paths=len(paths),
                                      sha256=digest, **timings, **delta)), flush=True)
    finally:
        worker.close()


if __name__ == '__main__':
    main()
