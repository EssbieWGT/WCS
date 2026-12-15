"""Read-only diagnostics export; never fetch links or change ingestion decisions."""
import argparse
import collections
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from criticalmention import private_path
from tricare_screening import fingerprint


def write_csv(path, rows, columns):
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def query(path, sql):
    if not path.is_file():
        return []
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(sql)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=ROOT/'.local-secrets/tricare-production.json')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding='utf-8-sig'))
    state = Path(cfg['state_dir'])
    work = Path(cfg['work_root'])
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output = private_path(args.output or state.parent/'diagnostics'/stamp)
    output.mkdir(parents=True, exist_ok=False)
    observations = query(state/'ingestion.sqlite', 'SELECT canonical,source,payload FROM observations')
    messages = query(state/'ingestion.sqlite', 'SELECT id,sha256,sender,status,error FROM messages')
    audit = query(Path(cfg.get('commercial_audit') or work/'masterdata/tricare-screening.sqlite'),
                  'SELECT * FROM screening')
    policy = 'commercial-v1-' + ('analytical' if cfg.get('analytical_relevance') else 'editorial')
    decisions = {row['fingerprint']: row for row in audit if row['policy'] == policy}
    needed = {row['canonical'] for row in observations}
    articles = {}
    csv.field_size_limit(100_000_000)
    with (work/'masterdata/tricare.csv').open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            if row.get('url') in needed:
                articles[row['url']] = row
    rows = []
    for observation in observations:
        payload = json.loads(observation['payload'])
        article = articles.get(observation['canonical'], {})
        decision = decisions.get(fingerprint(payload), {})
        rows.append(dict(source=observation['source'], canonical=observation['canonical'],
                         original_url=payload.get('original_url') or payload.get('link'),
                         title=payload.get('title'), outlet=payload.get('outlet'),
                         media_type=payload.get('media_type'), cm_message_id=payload.get('cm_message_id'),
                         published=payload.get('published') or payload.get('date'),
                         classification=decision.get('outcome'), criterion=decision.get('criterion'),
                         stage=decision.get('stage'), sentiment=article.get('sentiment'),
                         retrieval_error=article.get('error'),
                         duplicate_evidence=payload.get('dedup_evidence'),
                         potential_duplicates=json.dumps(payload.get('potential_duplicates', [])),
                         delivered_text=payload.get('text') or payload.get('summary') or payload.get('description'),
                         classified_article_text=article.get('text')))
    columns = ['source','canonical','original_url','title','outlet','media_type','cm_message_id','published',
               'classification','criterion','stage','sentiment','retrieval_error','duplicate_evidence',
               'potential_duplicates','delivered_text','classified_article_text']
    write_csv(output/'observations.csv', rows, columns)
    write_csv(output/'screening.csv', audit,
              ['fingerprint','policy','outcome','criterion','evidence','stage','payload','processed_at'])
    write_csv(output/'messages.csv', messages, ['id','sha256','sender','status','error'])
    summary = dict(created_at=datetime.now(timezone.utc).isoformat(),
                   source_observations=dict(collections.Counter(row['source'] for row in observations)),
                   message_statuses=dict(collections.Counter(row['status'] for row in messages)),
                   screening=dict(collections.Counter(row['criterion'] for row in audit if row['outcome']=='excluded')),
                   sentiments=dict(collections.Counter(row.get('sentiment','') for row in articles.values())),
                   cross_source_articles=sum(len(sources)>1 for sources in
                       ({r['source'] for r in observations if r['canonical']==key} for key in needed)))
    (output/'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    print(output)
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
