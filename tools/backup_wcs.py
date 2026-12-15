"""Create and verify a private local snapshot; never deletes or restores files."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]

def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

def main():
    target = ROOT / '.local-backups' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    target.mkdir(parents=True)
    entries = []
    excluded = {'.git', '.local-backups', '__pycache__', '.venv', 'venv'}
    def files():
        for directory, subdirs, filenames in os.walk(ROOT):
            subdirs[:] = [name for name in subdirs if name not in excluded]
            for name in filenames:
                yield Path(directory) / name
    for source in files():
        relative = source.relative_to(ROOT)
        if any(part in excluded for part in relative.parts) or not source.is_file() or source.suffix in ('.tmp', '.lock'):
            continue
        destination = target / 'application' / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Retry if a scheduled writer replaces the source during the copy.
        for attempt in range(3):
            before = digest(source)
            shutil.copy2(source, destination)
            if before == digest(destination) == digest(source):
                break
        else:
            raise RuntimeError(f'File changed during backup: {relative}')
        entries.append({'path': relative.as_posix(), 'sha256': before, 'bytes': destination.stat().st_size})
    # The existing repository has over 81 GiB of loose historical objects.
    # Current tracked files plus local state are sufficient for application rollback.
    subprocess.run(['git', 'archive', '--format=zip', '--output', str(target / 'tracked-tree.zip'), 'HEAD'],
                   cwd=ROOT, check=True)
    with zipfile.ZipFile(target / 'tracked-tree.zip') as archive:
        if archive.testzip():
            raise RuntimeError('Tracked tree archive verification failed')
    (target / 'manifest.json').write_text(json.dumps(entries, indent=2), encoding='utf-8')
    (target / 'VERIFIED.txt').write_text(f'Verified {len(entries)} files individually against source and copy.\n'
        'Excludes .git history (HEAD saved as tracked-tree.zip), virtualenvs (record package inventory separately), caches and incomplete .tmp writes.\n'
        'Per-file consistent snapshot; collection was not stopped.\n', encoding='utf-8')
    print(target, flush=True)
    print(f'Verified files: {len(entries)}; bytes: {sum(e["bytes"] for e in entries)}', flush=True)

if __name__ == '__main__':
    main()
