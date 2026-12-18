"""Small real-page extraction validation using the unchanged bounded browser worker."""
import argparse
import csv
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shadow',type=Path,required=True)
    args=parser.parse_args()
    shadow=args.shadow.resolve()
    shadow.relative_to((ROOT/'development').resolve())
    os.environ['WCS_TRICARE_CONFIG']=str(shadow/'config.json')
    csv.field_size_limit(100_000_000)
    with (ROOT/'development/reference.csv').open(encoding='utf-8-sig',newline='') as stream:
        reference=list(csv.DictReader(stream))
    queue_path=shadow/'masterdata/pending/tricare.json'
    primary=[]
    if queue_path.exists():
        queue=json.loads(queue_path.read_text(encoding='utf-8'))
        primary=[i['row'] for i in queue['items'] if i.get('result',{}).get('extraction_status')=='primary_article'][:2]
    candidates=primary+[reference[i] for i in (5,118)]
    import newsFunc as nf
    from tricare_quality import configured_cache,relevance
    results=[]
    for original in candidates:
        row=dict(original,link=original.get('link') or original.get('url'),tricare_quality=True)
        started=time.perf_counter()
        result=nf.process_articles([row])[0]
        results.append(dict(title=result['title'],url=result['url'],status=result.get('extraction_status'),
                            words=len(result.get('text','').split()),seconds=round(time.perf_counter()-started,3),
                            relevance=relevance(result),alert_title_preserved=result['title']==row['title']))
    cache=configured_cache()
    try:
        captures=[json.loads(r[0]) for r in cache.db.execute("SELECT payload FROM cache WHERE kind='html_capture'")]
    finally:cache.close()
    summary=dict(pages=results,captured_html=len(captures),seconds=round(sum(r['seconds'] for r in results),3),
                 note='Small purposive live-page validation; no tracking URLs requested or access controls bypassed.')
    (shadow/'extraction-validation.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':main()
