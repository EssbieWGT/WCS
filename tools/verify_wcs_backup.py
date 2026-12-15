"""Verify a snapshot or rehearse restoration into a new directory, without overwrites."""
import argparse
import json
from pathlib import Path
import shutil
from backup_wcs import digest

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--restore-to', type=Path)
    args = parser.parse_args()
    snapshot = args.snapshot.resolve()
    entries = json.loads((snapshot / 'manifest.json').read_text(encoding='utf-8'))
    source_root = snapshot / 'application'
    destination = args.restore_to.resolve() if args.restore_to else None
    if destination:
        destination.mkdir(parents=True, exist_ok=False)
    for entry in entries:
        relative = Path(entry['path'])
        source = (source_root / relative).resolve()
        source.relative_to(source_root.resolve())
        if digest(source) != entry['sha256']:
            raise ValueError(f'Backup hash mismatch: {relative}')
        if destination:
            target = (destination / relative).resolve()
            target.relative_to(destination)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            if digest(target) != entry['sha256']:
                raise ValueError(f'Restore hash mismatch: {relative}')
    print(f'Verified {len(entries)} snapshot files' + (' and restored copies' if destination else ''))

if __name__ == '__main__':
    main()
