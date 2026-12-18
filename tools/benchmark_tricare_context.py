"""Small isolated benchmark of the unchanged local relevance model; no URL fetching."""
import argparse
import csv
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import tricare_quality as quality


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference',type=Path)
    parser.add_argument('--output',type=Path,default=ROOT/'development/context-benchmark')
    parser.add_argument('--indices',default='0,101,106,107,108,260')
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    cfg=dict(work_root=str(args.output.resolve()),quality_pipeline=True,quality_context_llm=True)
    config_path=args.output/'config.json'
    config_path.write_text(json.dumps(cfg),encoding='utf-8')
    # Process-local environment only; never edits launcher or production config.
    os.environ['WCS_TRICARE_CONFIG']=str(config_path.resolve())
    csv.field_size_limit(100_000_000)
    with args.reference.open(encoding='utf-8-sig',newline='') as stream:
        rows=list(csv.DictReader(stream))
    results=[]
    started=time.perf_counter()
    for index in map(int,args.indices.split(',')):
        row=rows[index].copy()
        before=quality._context_calls
        item_started=time.perf_counter()
        retained=quality.review_result(row,row)
        result=dict(index=index,title=row['title'],retain=retained,level=row.get('relevance_level'),
                    calls=quality._context_calls-before,seconds=round(time.perf_counter()-item_started,3))
        results.append(result)
        print(json.dumps(result),flush=True)
    summary=dict(model='qwen3:8b',records=results,calls=quality._context_calls,seconds=round(time.perf_counter()-started,3),
                 limitations='Small purposive sample, not a full hourly throughput or accuracy benchmark; legacy extraction cannot support negative exclusions.')
    (args.output/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()
