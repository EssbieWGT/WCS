"""Local-only existing Clips preview, with isolated upload/editorial folders."""
import argparse
import os
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evaluation',type=Path,default=ROOT/'development/evaluation-v2')
    parser.add_argument('--port',type=int,default=5058)
    parser.add_argument('--workspace',type=Path,default=ROOT/'development/preview-v2')
    args=parser.parse_args()
    from dotenv import load_dotenv
    # Existing login settings are read into this process; no environment file is edited.
    load_dotenv(ROOT.parent.parent/'.env')
    preview=args.workspace.resolve()
    preview.relative_to((ROOT/'development').resolve())
    uploads=preview/'uploads'
    editorial=preview/'editorial'
    uploads.mkdir(parents=True,exist_ok=True)
    editorial.mkdir(parents=True,exist_ok=True)
    shutil.copy2(args.evaluation/'tricare.stories.json',uploads/'tricare.stories.json')
    source=args.evaluation/'tricare.csv'
    shutil.copy2(source if source.exists() else ROOT/'development/reference.csv',uploads/'tricare.csv')
    existing=ROOT.parent.parent/'uploads/tricareview.csv'
    if existing.exists() and not (editorial/'tricareview.csv').exists():
        shutil.copy2(existing,editorial/'tricareview.csv')
    os.environ.update(WCS_UPLOAD_FOLDER=str(uploads),WCS_PERSISTENT_UPLOAD_FOLDER=str(editorial),WCS_TRICARE_STORIES='1')
    sys.path.insert(0,str(ROOT))
    from app import app
    app.run(host='127.0.0.1',port=args.port,debug=False,use_reloader=False)


if __name__=='__main__':main()
