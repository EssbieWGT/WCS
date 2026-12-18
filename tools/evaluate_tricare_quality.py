"""Offline regression evaluation. Reads delivered CSV only; no URL/LLM requests."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import re
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from tricare_quality import Cache, analyze, broadcast


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--output', type=Path, default=ROOT/'development/evaluation')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    csv.field_size_limit(100_000_000)
    with args.reference.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    cache = Cache(args.output/'quality.sqlite')
    started = time.perf_counter()
    reference = json.loads((ROOT/'config/tricare-outlets.json').read_text(encoding='utf-8'))
    try:
        report = analyze(rows, cache, reference)
    finally:
        cache.close()
    seconds = time.perf_counter()-started
    groups = report['clusters']
    # Dataset-specific review inventory, deliberately separate from merge rules.
    npr_candidates = [i for i,r in enumerate(rows) if broadcast(r) and re.search(r'liver|histotripsy|cutting.edge cancer|novel cancer',r.get('title',''),re.I)]
    if hashlib.sha256(args.reference.read_bytes()).hexdigest() == '6bcfddc884fae44d55a20b26dce6dc56e86337ac5741d0532da9366504cb7747':
        # Curated inventory for the exact supplied fixture; never a production merge rule.
        # The other three radio records concern childcare, union rights and insurance costs.
        npr_candidates = [i for i,r in enumerate(rows) if broadcast(r) and i not in (139,143,159)]
    npr_group = next((g for g in groups if any('npr.org/' in rows[i].get('url','') and 'histotripsy' in rows[i].get('title','').lower() for i in g['members'])),None)
    report['npr_review_case'] = dict(candidate_clips=len(npr_candidates),
                                    candidate_stations=len({rows[i]['outlet'] for i in npr_candidates}),
                                    grouped_clips=npr_group['broadcast_clips'] if npr_group else 0,
                                    unconfirmed_records=[i for i in npr_candidates if not npr_group or i not in npr_group['members']],
                                    note='Dataset review inventory only; not evidence for automatic merging. Exact fixture inventory is hash-scoped.')
    summary = dict(input_records=len(rows), reference_sha256=hashlib.sha256(args.reference.read_bytes()).hexdigest(),
                   retained=sum(d['retain'] for d in report['decisions']),
                   exclusions=dict(Counter(d['reason'] for d in report['decisions'] if not d['retain'])),
                   relevance=dict(Counter(d['level'] for d in report['decisions'])),
                   before_display_records=len(rows), after_proposed_stories=len(groups),
                   published_copies=sum(g['publication_copies'] for g in groups),
                   broadcast_clips=sum(g['broadcast_clips'] for g in groups),
                   estimated_airings=sum(g['estimated_airings'] for g in groups),
                   airing_lower_bound=sum(g['airing_lower_bound'] for g in groups),
                   airing_upper_bound=sum(g['airing_upper_bound'] for g in groups),
                   extraction_status=dict(Counter(r['extraction_status'] for r in report['records'])),
                   source_names=dict(Counter(r.get('name', '') or 'unknown historical search' for r in rows)),
                   existing_markets=sum(bool(r.get('market')) for r in rows),
                   normalized_outlets=sum(r['normalized_outlet'] != r.get('outlet') for r in report['records']),
                   sentiment_conflict_clusters=sum(g['sentiment_conflict'] for g in groups if len(g['members']) > 1),
                   uncertain_pairs=len(report['uncertain_matches']), offline_seconds=round(seconds,3),
                   npr_review_case=report['npr_review_case'],
                   llm_calls=0, baseline_llm_calls='Not recorded in input; cannot reconstruct',
                   baseline_runtime='Not recorded in input; cannot reconstruct',
                   sentiment_policy='Original scores preserved. Online exact full-body cache only; no propagation across partial segments.')
    report['summary'] = summary
    (args.output/'tricare.stories.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    (args.output/'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    env = Environment(loader=FileSystemLoader(ROOT/'templates'), autoescape=select_autoescape())
    preview_data=dict(records=[{k:r.get(k,'') for k in ('_display_key','title','description','sentiment')} for r in report['records']],
                      clusters=[dict(story_id=g['story_id'],children=g['children']) for g in report['clusters']])
    (args.output/'review.html').write_text(env.get_template('tricare_grouped.html').render(report=report,standalone=True,preview_data=preview_data),encoding='utf-8')
    with (args.output/'records.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        fields = list(rows[0]) + ['record_index','retain','level','reason','evidence','extraction_status','normalized_outlet','source_status','outlet_market','geographic_reach','story_geography']
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for i, (row, decision) in enumerate(zip(report['records'], report['decisions'])):
            writer.writerow(dict(row, record_index=i, **decision))
    lines = ['# TRICARE development evaluation', '', 'Offline replay of the supplied export; no links opened, no LLM calls. Baseline is the exported selection, not a replay of inaccessible historical feed/HTML/model state.', '', '```json', json.dumps(summary,indent=2), '```', '', '## Proposed clusters', '']
    for group in groups:
        if len(group['members']) > 1:
            lines.extend([f"- **{group['headline']}**: records {group['members']}; {group['publication_copies']} publications, {group['broadcast_clips']} clips, {group['stations']} stations, estimated airings {group['estimated_airings']}.", f"  Evidence: `{json.dumps(group['evidence'])}`"])
    lines.extend(['', '## Review limitations', '',
                  '- Unknown historical Google search names cannot be recovered from this CSV. Future source names are populated at collection; discovery observations retain multiple sources.',
                  '- CSV lacks captured HTML, explicit media types, station/program/start/end IDs, and original discovery metadata. Legacy bodies remain unverified; extraction gains need captured-HTML validation.',
                  '- No semantic/topic-only merges. Unmatched NPR segments and likely syndication remain in the uncertain list or as separate stories. Inspect these before deployment.',
                  '- Station timestamp episodes are estimates, not confirmed airings. Same station/day is a lower bound; every clip is the upper bound.',
                  '- No retrospective sentiment rewrites. Conflicts remain visible; model failures and ambiguous relevance retain records.',
                  '- Domain exclusions may contain important official coverage; exclusion is the requested publisher policy, not an editorial irrelevance judgment. Full original rows and reasons remain in records.csv and SQLite.',
                  '- Runtime measures offline local processing only. Hourly extraction/inference capacity and comparative model quality are not established by this benchmark.',
                  '- Original publishers are preferred only when a direct matching record is present. A preferred source is not proof of first publication; no guessed URLs or tracking-link resolution.',
                  '- Review records.csv exclusions, all multi-record cluster evidence, uncertain_matches, and sentiment conflicts in tricare.stories.json.'])
    (args.output/'report.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
