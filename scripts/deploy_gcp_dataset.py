#!/usr/bin/env python3
"""Deploy or recover a dataset on the serving VM through IAP SSH."""
import argparse
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.deploy_gcp_app import SSHError, remote, validate
from scripts import release_record as releases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', 'deploy', 'rollback', 'recover'))
    parser.add_argument('--target', required=True, type=Path, help='Deployment target JSON, as used by deploy_gcp_app.py')
    parser.add_argument('--prefix', help='Relative deployment bucket prefix containing the dataset, e.g. datasets/test')
    parser.add_argument('--graph-sha256', help='SHA256 of the decompressed graph.bin')
    parser.add_argument('--metadata-sha256', help='SHA256 of the decompressed metadata.sqlite')
    parser.add_argument('--probe', type=Path, help='JSON search probe for the new dataset; defaults to target probe')
    args = parser.parse_args()
    target = json.loads(args.target.read_text())
    validate(target)
    deploy_options = (args.prefix, args.graph_sha256, args.metadata_sha256)
    if args.action == 'deploy':
        if not all(deploy_options):
            parser.error('deploy requires --prefix, --graph-sha256 and --metadata-sha256')
        if not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', args.prefix):
            parser.error('--prefix must be a relative deployment bucket prefix')
        if not all(re.fullmatch(r'[0-9a-f]{64}', digest) for digest in deploy_options[1:]):
            parser.error('Dataset SHA256 values must be 64 lowercase hexadecimal characters')
    elif any(deploy_options) or args.probe:
        parser.error('Dataset options are only valid for deploy')
    probe = json.loads(args.probe.read_text()) if args.probe else target['probe']
    if args.action == 'deploy':
        validate(dict(target, probe=probe))

    # Identity verification precedes any storage access or lock acquisition.
    status = remote(target, 'dataset-status')
    if args.action == 'status':
        print(json.dumps(status, sort_keys=True))
        return
    bucket = releases.open_bucket(target['bucket'], target['project'])
    with releases.exclusive(bucket):
        record, _ = releases.read(bucket, target['project'])
        kwargs = dict(ip=record['ip'], expected=record['active']['sha256'])
        # A deploy followed by rollback can restore active while changing previous.
        kwargs['expected_selection'] = {k: v for k, v in status.items() if k != 'running'}
        if args.action == 'deploy':
            kwargs.update(prefix=args.prefix, graph=args.graph_sha256,
                          metadata=args.metadata_sha256, probe=probe)
        result = remote(target, 'dataset-' + args.action, **kwargs)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except SSHError as error:
        raise SystemExit(str(error)) from None
