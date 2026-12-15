"""Back up the live app's existing CSV download routes without following article URLs."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from criticalmention import private_path
from email_safety import guarded_get


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    output = private_path(args.output)
    output.mkdir(parents=True, exist_ok=False)
    base = 'https://wcsclips.onrender.com'
    with guarded_get(base + '/debug', timeout=45) as response:
        response.raise_for_status()
        page = response.text
    manifest = []
    for label, route, folder in (('Temporary Storage Files', 'uploads', 'temporary'),
                                 ('Persistent Storage Files', 'files', 'persistent')):
        match = re.search(re.escape(label) + r':</h3>\s*(\[.*?\])', page, re.S)
        if not match:
            raise RuntimeError('Could not inventory live storage: ' + label)
        names = ast.literal_eval(match.group(1))
        for name in names:
            if not isinstance(name, str) or Path(name).name != name or '/' in name or '\\' in name:
                raise RuntimeError('Unexpected file name in live inventory')
            with guarded_get(base + '/' + route + '/' + quote(name, safe=''), timeout=45) as response:
                response.raise_for_status()
                content = response.content
            path = output / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise RuntimeError('Backup verification failed')
            manifest.append(dict(storage=folder, name=name, bytes=len(content), sha256=digest))
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(json.dumps(dict(files=len(manifest), persistent=sum(r['storage']=='persistent' for r in manifest),
                          bytes=sum(r['bytes'] for r in manifest), backup=str(output))))


if __name__ == '__main__':
    main()
