"""Copy the legacy public dumps using a reviewed local inventory. No default writes."""
import argparse
import json
from pathlib import Path

from dataset_storage import PACKED, check_date, copy_once, identity, inventory, open_bucket, verify_copy


def destinations(objects):
    packed = set()
    historical = set()
    reports = set()
    for name, item in objects.items():
        prefix, date, file = name.split('/')
        check_date(date)
        if prefix != 'dumps' or not item['size'] or not item['crc32c']:
            raise ValueError('Unexpected source: ' + name)
        if file in PACKED:
            packed.add(date)
        elif file == 'sdow.sqlite.gz':
            historical.add(date)
        elif file == 'output.txt':
            reports.add(date)
        else:
            raise ValueError('Unknown file: ' + name)
    if len(packed) != 1 or not historical or not reports <= historical:
        raise ValueError('Expected one packed release and dated SQLite exports')
    latest, = packed
    if latest <= max(historical):
        raise ValueError('Packed release must be newest')
    mapping = {key: ('archive/' + key.removeprefix('dumps/'), 'COLDLINE')
               for key in objects if key.split('/')[1] != latest}
    for file in PACKED:
        key = f'dumps/{latest}/{file}'
        if key not in objects:
            raise ValueError('Incomplete packed release')
        mapping[key] = ('latest/' + file, 'STANDARD')
    return mapping


def plan(bucket):
    objects = {name: identity(obj) for name, obj in inventory(bucket, 'dumps/').items()}
    destinations(objects)
    return {'bucket': bucket.name, 'objects': objects}


def execute(bucket, report, action):
    if report['bucket'] != bucket.name:
        raise ValueError('Wrong bucket')
    expected = report['objects']
    mapping = destinations(expected)
    sources = inventory(bucket, 'dumps/')
    if (action == 'copy' or (action == 'verify' and sources)) and sources.keys() != expected.keys():
        raise ValueError('Source inventory changed')
    for name, obj in sources.items():
        if identity(obj) != expected.get(name):
            raise ValueError('Source changed: ' + name)
    targets = inventory(bucket, 'archive/') | inventory(bucket, 'latest/')
    if targets.keys() - {name for name, _ in mapping.values()}:
        raise ValueError('Unexpected destination objects')
    for name, (target, tier) in mapping.items():
        if target in targets or action != 'copy':
            verify_copy(expected[name], targets.get(target), tier)
    if action == 'copy':
        for name, (target, tier) in mapping.items():
            copy_once(bucket, sources[name], target, tier)
        execute(bucket, report, 'verify')
    elif action == 'cleanup':
        for name, obj in sources.items():
            target, tier = mapping[name]
            verify_copy(expected[name], bucket.get_blob(target), tier)
            bucket.delete_blob(name, if_generation_match=obj.generation)
        if inventory(bucket, 'dumps/'):
            raise ValueError('Source prefix is not empty')
        execute(bucket, report, 'verify')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'copy', 'verify', 'cleanup'])
    parser.add_argument('--bucket', required=True)
    parser.add_argument('--billing-project', required=True)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--confirm-cleanup', action='store_true')
    args = parser.parse_args()
    if args.action == 'cleanup' and not args.confirm_cleanup:
        parser.error('Cleanup requires --confirm-cleanup')
    bucket = open_bucket(args.bucket, args.billing_project)
    if args.action == 'plan':
        report = plan(bucket)
        with args.inventory.open('x') as out:
            json.dump(report, out, indent=2, sort_keys=True)
    else:
        report = json.loads(args.inventory.read_text())
        execute(bucket, report, args.action)
    for name, (target, tier) in destinations(report['objects']).items():
        print(name, '->', target, tier)
    print(args.action, 'complete:', len(report['objects']), 'objects')


if __name__ == '__main__':
    main()
