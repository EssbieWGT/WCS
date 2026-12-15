#script to try applying Zero Shot Classification to collected results from an RSS feed. 

from collections import defaultdict
from transformers import pipeline
from tqdm import tqdm
import pandas as pd
from datetime import timedelta
import torch
import random
import numpy as np
import warnings
import os

# === Configuration === #
#silence this obnoxious warning that doesn't affect anything 
warnings.filterwarnings("ignore", message="Length of IterableDataset")


# === set random === # 
# Set seeds
torch.manual_seed(23)
random.seed(23)
np.random.seed(23)

# === Utility Functions === #

# === Initialize Hugging Face zero-shot classifier ===
EPN_NO_PATH = "./masterdata/epnNo.csv"

# === Initialize Hugging Face zero-shot classifier ===
classifier = None


def get_classifier():
    global classifier
    if classifier is None:
        print("Loading zero-shot classification model (BART-large-MNLI) onto GPU...", flush=True)
        classifier = pipeline(
            "zero-shot-classification", model="facebook/bart-large-mnli",
            hypothesis_template="This news headline discusses {}.", device=0,
        )
    return classifier

### HANDLES/RETURNS DICT 
def batch_classify_articles(data_list, ISSUE_LIST, batch_size=16, epn_no_path=EPN_NO_PATH,
                            *, on_decision=None, should_stop=None):
    """Checkpoint every classified batch and keep unprocessed entries retryable."""
    from safe_files import write_csv_atomic
    labels = [issue["prompt_label"] for issue in ISSUE_LIST]
    issues = {issue["prompt_label"]: issue for issue in ISSUE_LIST}
    accepted = []
    model = get_classifier()
    for start in tqdm(range(0, len(data_list), batch_size), desc="Classifying Batches"):
        if should_stop and should_stop():
            break
        rows = data_list[start:start + batch_size]
        results = model([row.get("title") or "" for row in rows], labels, multi_label=True)
        if not isinstance(results, list):
            results = [results]
        if len(results) != len(rows):
            raise ValueError("Classifier returned a different number of results than inputs")
        decisions = []
        rejected = []
        for original, result in zip(rows, results):
            row = dict(original)
            label = result["labels"][0] if result and result.get("labels") else None
            score = float(result["scores"][0]) if result and result.get("scores") else 0
            issue = issues.get(label)
            if issue and score >= issue["threshold"]:
                row.update(name=issue["name"], classified_issue=issue["name"], classified_score=score)
                accepted.append(row)
                decisions.append((row, "accepted"))
            else:
                row.update(name=None, classified_issue=None, classified_score=None)
                rejected.append(row)
                decisions.append((row, "rejected"))
        if rejected:
            new = pd.DataFrame(rejected)
            existing = pd.read_csv(epn_no_path) if os.path.exists(epn_no_path) else pd.DataFrame()
            combined = pd.concat([existing, new], ignore_index=True, sort=False)
            combined = combined.drop_duplicates(subset="link", keep="first")
            write_csv_atomic(combined, epn_no_path)
        if on_decision:
            for row, outcome in decisions:
                on_decision(row, outcome)
    return accepted


### HANDLES EVERYTHING AS A DF 
# def batch_classify_articles(df, batch_size=16, epn_no_path: str = EPN_NO_PATH):
#     df = pd.DataFrame(df)
#     issue_list = ISSUE_LIST
#     candidate_labels = [issue["prompt_label"] for issue in issue_list]
#     prompt_label_to_name = {issue["prompt_label"]: issue["name"] for issue in issue_list}
#     prompt_label_to_threshold = {issue["prompt_label"]: issue["threshold"] for issue in issue_list}

#     titles = df['title'].fillna("").tolist()
#     batched_titles = [titles[i:i+batch_size] for i in range(0, len(titles), batch_size)]

#     all_results = []

#     print(f"⚡ Running batch classification on {len(titles)} articles...")
#     for batch in tqdm(batched_titles, desc="Classifying Batches"):
#         outputs = classifier(batch, candidate_labels, multi_label=True)
#         if not isinstance(outputs, list):
#             outputs = [outputs]
#         all_results.extend(outputs)

#     classified_issues = []
#     confidence_scores = []
#     entries_name_values = []

#     for result in all_results:
#         if not result or "labels" not in result or "scores" not in result:
#             classified_issues.append(None)
#             confidence_scores.append(None)
#             entries_name_values.append(None)
#             continue

#         top_prompt_label = result['labels'][0]
#         top_score = result['scores'][0]

#         matched_issue_name = prompt_label_to_name.get(top_prompt_label, None)
#         required_threshold = prompt_label_to_threshold.get(top_prompt_label, 0.5)

#         if top_score >= required_threshold and matched_issue_name:
#             classified_issues.append(matched_issue_name)
#             confidence_scores.append(top_score)
#             # ✅ TWEAK #1: only store the TOP predicted label
#             entries_name_values.append(top_prompt_label)
#         else:
#             classified_issues.append(None)
#             confidence_scores.append(None)
#             entries_name_values.append(None)

#     df['classified_issue'] = classified_issues
#     df['classified_score'] = confidence_scores
#     df['name'] = entries_name_values

#     label_counts = df['classified_issue'].value_counts(dropna=False)
#     print("\n📊 Classification Summary:")
#     print(label_counts)

#     # === Handle rejected rows -> append to ./masterdata/epnNo.csv and save ===
#     rejected_mask = df['classified_issue'].isna()
#     rejected_rows = df.loc[rejected_mask].copy()

#     if not rejected_rows.empty:
#         try:
#             if os.path.exists(epn_no_path):
#                 existing = pd.read_csv(epn_no_path)
#                 combined = pd.concat([existing, rejected_rows], ignore_index=True, sort=False)
#             else:
#                 combined = rejected_rows

#             # ✅ TWEAK #2: Prefer de-dup by 'url', fall back to 'id', else general
#             if 'url' in combined.columns and combined['url'].notna().any():
#                 combined = combined.drop_duplicates(subset=['url'], keep='first')
#             elif 'id' in combined.columns and combined['id'].notna().any():
#                 combined = combined.drop_duplicates(subset=['id'], keep='first')
#             else:
#                 combined = combined.drop_duplicates(keep='first')

#             combined.to_csv(epn_no_path, index=False)
#             print(f"📝 Rejected rows appended and saved to: {epn_no_path}  (rows: {len(combined)})")
#         except Exception as e:
#             print(f"⚠️ Could not update {epn_no_path}: {e}")
#     else:
#         print("✅ No rejected rows to append to epnNo.csv")

#     return df
