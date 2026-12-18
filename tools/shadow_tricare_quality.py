"""Bounded real ingestion using copied private state; never touches production outputs."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
sys.dont_write_bytecode=True


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--production-config',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--seconds',type=int,default=900)
    args=parser.parse_args()
    out=args.output.resolve()
    out.relative_to((ROOT/'development').resolve())
    out.mkdir(parents=True,exist_ok=False)
    cfg=json.loads(args.production_config.read_text(encoding='utf-8-sig'))
    production=Path(cfg['work_root']).resolve()
    state=Path(cfg['state_dir']).resolve()
    tracked=[args.production_config,Path(cfg['token_file']),Path(cfg['credentials_file'])]
    for folder in ('data','uploads','masterdata','timestamps'):
        (out/folder).mkdir()
    before={str(p):sha(p) for p in tracked}
    # Snapshot SQLite with its backup API rather than copying a possibly live WAL.
    (out/'gmail').mkdir()
    with sqlite3.connect((state/'ingestion.sqlite').as_uri()+'?mode=ro',uri=True) as src, sqlite3.connect(out/'gmail/ingestion.sqlite') as dst:
        src.backup(dst)
    if (state/'raw').exists():
        shutil.copytree(state/'raw',out/'gmail/raw')
    for key in ('token_file','credentials_file'):
        target=out/Path(cfg[key]).name
        shutil.copy2(cfg[key],target)
        cfg[key]=str(target)
    # Use only a copied recent baseline; source metadata remains in the copied CM store.
    baseline=production/'data/tricare.csv'
    shutil.copy2(baseline,out/'masterdata/tricare.csv')
    shutil.copy2(baseline,out/'data/tricare.csv')
    shutil.copy2(baseline,out/'uploads/tricare.csv')
    cfg.update(work_root=str(out),state_dir=str(out/'gmail'),quality_pipeline=True,
               quality_cache=str(out/'masterdata/tricare-quality.sqlite'),
               commercial_audit=str(out/'masterdata/tricare-screening.sqlite'),
               quality_html_dir=str(out/'captured-html'),
               quality_context_max_calls=10,quality_context_llm=True)
    config_path=out/'config.json'
    config_path.write_text(json.dumps(cfg,indent=2),encoding='utf-8')
    os.environ.update(WCS_TRICARE_CONFIG=str(config_path),WCS_WORK_DEADLINE=str(time.time()+args.seconds),PYTHONDONTWRITEBYTECODE='1')
    os.environ.pop('WCS_RESUME_ONLY',None)
    from resumable_updates import run_update
    from tricare_sources import sources,classifier
    import aiFunc as ai
    started=time.perf_counter()
    status=run_update('tricare',archive=str(out/'masterdata/tricare.csv'),data=str(out/'data/tricare.csv'),
        uploads=str(out/'uploads/tricare.csv'),timestamps=str(out/'timestamps/tricareTS.json'),
        rejects=str(out/'masterdata/TricareNo.csv'),classifier=classifier,always_accept=ai.tricare_always_accept,
        sources=sources,days=3,sentiment=True,companies=None)
    summary=dict(seconds=round(time.perf_counter()-started,3),exit_status=status,budget_seconds=args.seconds,
                 production_private_files_unchanged={str(p):sha(p)==before[str(p)] for p in tracked},
                 baseline_sha256=sha(baseline),copied_ingestion_state=True,live_readonly_gmail=True)
    pending=out/'masterdata/pending/tricare.json'
    if pending.exists():
        queue=json.loads(pending.read_text(encoding='utf-8'))
        summary['pending_stages']=dict(Counter(i['stage'] for i in queue['items']))
        summary['pending_sources']=len(queue['sources'])
    sidecar=out/'uploads/tricare.stories.json'
    if sidecar.exists():
        report=json.loads(sidecar.read_text(encoding='utf-8'))
        summary.update(records=len(report['records']),stories=len(report['clusters']),
            extraction=dict(Counter(r['extraction_status'] for r in report['records'])),
            pending_story_sentiment=sum(g.get('display_sentiment','')=='' for g in report['clusters']))
    dbpath=out/'masterdata/tricare-quality.sqlite'
    if dbpath.exists():
        with sqlite3.connect(dbpath) as db:
            summary['cached_values']=dict(db.execute('SELECT kind,COUNT(*) FROM cache GROUP BY kind'))
            decisions=[json.loads(r[0]) for r in db.execute('SELECT payload FROM decisions')]
            summary['decision_reasons']=dict(Counter(d['reason'] for d in decisions))
    (out/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2),flush=True)


if __name__=='__main__':
    main()
