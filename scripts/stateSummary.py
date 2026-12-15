#py ./scripts/stateSummary.py 
#this version tries to use KIMI via the ollama api. 
#key is a1586c73cee24580b2c9ebe4e36dfdac.osxbfBGXb_9SUnAoT7brHxnU

import re
import json
from collections import defaultdict
from tqdm import tqdm
import docx
from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.style import WD_STYLE_TYPE
from docx.shared import Inches
from docx.oxml.shared import OxmlElement, qn
import pandas as pd
from datetime import timedelta
import concurrent.futures
import requests
import torch
import random
import numpy as np
import warnings
import getFunc as gf

now = gf.datetime.now()
timestamp = now.isoformat()

# === Configuration === #
#silence this obnoxious warning that doesn't affect anything 
warnings.filterwarnings("ignore", message="Length of IterableDataset")

ISSUE_LIST = [
    {
        "name": "State Budget",
        "description": "Analysis of the state's financial situation, including deficits, surpluses, revenue forecasts, and potential budget cuts or increases.",
        "prompt_label": "State Budget (state revenue, deficits, financial issues, budget cuts)",
        "threshold": 0.7
    },
    {
        "name": "K-12 Education",
        "description": "Discussions related to primary and secondary education, including funding, teacher salaries, curriculum changes, standardized testing, and school choice.",
        "prompt_label": "K-12 Education Funding (funding, schools, curriculum)",
        "threshold": 0.7
    },
    {
        "name": "Public Health",
        "description": "Discussions related to the healthcare industry, doctors, hospitals, and any current concerns about disease outbreaks in the state.",
        "prompt_label": "Public Health (disease outbreaks, healthcare access, hospitals)",
        "threshold": 0.7
    },
    {
        "name": "Public Opinion Polls",
        "description": "Reports, results, and analysis of public opinion surveys conducted in the state on political issues, government performance, candidates, or major policy debates.",
        "prompt_label": "Public Surveys Results (survey results, voter attitudes, public sentiment)",
        "threshold": 0.7
    }, 
    {
        "name": "Protests and Civil Unrest",
        "description": "Reports about protests, demonstrations, marches, rallies, civil disobedience, political unrest, strikes, or significant public gatherings related to political or social causes in the state.",
        "prompt_label": "Protests and Civil Unrest (demonstrations, marches, rallies, strikes, political unrest, civil disobedience)",
        "threshold": 0.95
    }, 
    {
        "name": "Immigration and Immigration Enforcement",
        "description": "Reports and discussions related to immigration issues in the state, including efforts to support and protect immigrants, as well as efforts to detain and deport them.",
        "prompt_label": "Immigration and Immigration Enforcement (immigrants, migrants, migrant workers, legal aliens, illegal aliens, ICE, homeland security)",
        "threshold": 0.90
    }

]

# === set random === # 
# Set seeds
torch.manual_seed(23)
random.seed(23)
np.random.seed(23)

# # Optional: make CUDA math deterministic (slightly slower)
# this throws an error 
# torch.use_deterministic_algorithms(True)

# === Load and Filter Data === #

df = pd.read_csv("./masterdata/states.csv")
df = df.drop_duplicates(subset='title', keep='first')
df['dateFilter'] = pd.to_datetime(df['published'], errors='coerce')
cutoff = pd.Timestamp.now(tz='UTC') - timedelta(days=1)
df = df[df['dateFilter'] >= cutoff].drop("dateFilter", axis=1)
# df = df[df['name'].str.contains("Alabama|Wisconsin|Kansas", na=False)]
df2 = pd.read_csv("./static/media_outlets.csv")
df['name'] = df['name'].map(df2.set_index('name')['state'])

# === Utility Functions === #
def call_ollama(prompt, model="mistral-nemo", temperature=0): #03/20/26 switch to kimi-k2.5, from k2-thinking #04/23/26 switched from kimi-k2.6:cloud" back to local llama3.1 because of premium tier shift.
    """
    Call the local Ollama server, which will proxy to the Kimi K2 Thinking
    cloud model (kimi-k2-thinking:cloud) if you’ve signed in and enabled cloud.
    """
    try:
        payload = {
            "model": model,
            "prompt": prompt,
            "temperature": temperature,
            "stream": False,
        }

        response = requests.post(
            "http://localhost:11434/api/generate",
            json=payload,
            timeout=600,  # K2 can think for a while on long texts
        )
        response.raise_for_status()
        data = response.json()

        # Standard Ollama /generate response has "response"
        return data.get("response", "").strip()
    except Exception as e:
        print(f"Error during Ollama API request: {e}")
        return ""

def clean_text(text):
    text = re.sub(r'<[^>]+>', '', str(text))
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

from transformers import pipeline
from tqdm import tqdm

# === Initialize Hugging Face zero-shot classifier ===
print("🚀 Loading zero-shot classification model (BART-large-MNLI) onto GPU...")
classifier = pipeline(
    "zero-shot-classification",
    model="facebook/bart-large-mnli",
    hypothesis_template="This news headline discusses {}.",  # Key quality boost
    device=0  # CUDA
)

def batch_classify_articles(df, issue_list, batch_size=16):
    candidate_labels = [issue["prompt_label"] for issue in issue_list]
    prompt_label_to_name = {issue["prompt_label"]: issue["name"] for issue in issue_list}
    prompt_label_to_threshold = {issue["prompt_label"]: issue["threshold"] for issue in issue_list}

    titles = df['title'].fillna("").tolist()
    batched_titles = [titles[i:i+batch_size] for i in range(0, len(titles), batch_size)]

    all_results = []

    print(f"⚡ Running batch classification on {len(titles)} articles...")
    for batch in tqdm(batched_titles, desc="Classifying Batches"):
        outputs = classifier(batch, candidate_labels, multi_label=True)
        if not isinstance(outputs, list):
            outputs = [outputs]
        all_results.extend(outputs)

    classified_issues = []
    confidence_scores = []

    for result in all_results:
        if not result or "labels" not in result or "scores" not in result:
            classified_issues.append(None)
            continue

        top_prompt_label = result['labels'][0]
        top_score = result['scores'][0]

        matched_issue_name = prompt_label_to_name.get(top_prompt_label, None)
        required_threshold = prompt_label_to_threshold.get(top_prompt_label, 0.5)  # default to 0.5 if missing

        if top_score >= required_threshold and matched_issue_name:
            classified_issues.append(matched_issue_name)
            confidence_scores.append(top_score)
        else:
            classified_issues.append(None)
            confidence_scores.append(None)

    df['classified_issue'] = classified_issues
    df['classified_score'] = confidence_scores

    label_counts = df['classified_issue'].value_counts(dropna=False)
    print("\n📊 Classification Summary:")
    print(label_counts)

    return df


def classify_issues(row, issue_list):
    """
    Classify an article based on its headline/title using enriched prompt labels.
    If the top score is below threshold, return SKIP.
    """
    title = str(row.get("title", "")).strip()
    if not title:
        print(f"⚠️ Warning: Empty title for classification.")
        return []

    # Prepare enriched candidate labels
    candidate_prompt_labels = [issue["prompt_label"] for issue in issue_list]

    try:
        result = classifier(title, candidate_prompt_labels, multi_label=False)

        if not result or "labels" not in result or "scores" not in result:
            print(f"⚠️ Warning: No classification result for title: {title[:60]}...")
            return []

        top_prompt_label = result['labels'][0]
        top_score = result['scores'][0]

        # Map back from prompt_label to clean name
        prompt_label_to_name = {issue["prompt_label"]: issue["name"] for issue in issue_list}
        matched_issue_name = prompt_label_to_name.get(top_prompt_label, None)

        if top_score >= threshold and matched_issue_name:
            return [matched_issue_name]
        else:
            print(f"⚠️ Low confidence ({top_score:.2f}) for '{top_prompt_label}' on title: {title[:60]}... Skipping.")
            return []
    except Exception as e:
        print(f"❗ Error during zero-shot classification: {e}")
        return []


def summarize_article_for_issue(issue_data, text, state):
    issue_name = issue_data["name"]
    issue_description = issue_data["description"]
    
    prompt = f"""You are writing a policy briefing report.

Summarize the following {state} news article focusing **only** on the issue: "{issue_name}" as described below.

Issue Description:
{issue_description}

Article Text:
{text}

Instructions:
- Write a TL:DR summary of the article.
- Use no more than 5 sentences.
- Prefer highlighting government, policy, or political impacts if mentioned.
- If the article mentions {issue_name} at all, summarize it.
- If {issue_name} is not mentioned anywhere in the article, summarize how the article might relate to {issue_name}.
  (do not explain, do not summarize, do not add any other text, do not us the phrase "TL;DR" in your response)

Output:
(Respond with only the summary)
"""
    result = call_ollama(prompt)
    if result.strip().upper() == "SKIP":
        return None
    return result.strip()



def process_article(row, issue_list):
    state = row.get("name", "Unknown")
    title = row.get("title", "No Title")
    outlet = row.get("outlet", "No Outlet")
    url = row.get("url", "")
    score = row.get("classified_score", None)  # <--- NEW
    text = clean_text(row.get("text", ""))

    if not text:
        return state, {}

    issue_name = row.get("classified_issue")
    article_issue_data = defaultdict(list)

    if issue_name:
        issue_data = next((i for i in issue_list if i["name"] == issue_name), None)
        if issue_data:
            summary = summarize_article_for_issue(issue_data, text, state)
            if summary:
                article_issue_data[issue_name].append((summary, title, outlet, url, score))  # <--- NEW
    return state, article_issue_data



def analyze_issues_parallel(df, issue_list, max_workers=4):
    print("🔎 Pre-classifying all headlines...")
    df = batch_classify_articles(df, issue_list)
    #remove articles classified as "None"
    df = df[df['classified_issue'].notna()]

    state_issue_articles = defaultdict(lambda: defaultdict(list))
    with tqdm(total=len(df), desc="Processing Articles") as pbar:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(process_article, row, issue_list) for _, row in df.iterrows()]
            for future in concurrent.futures.as_completed(futures):
                state, article_data = future.result()
                if state and article_data:
                    for issue, article_info_list in article_data.items():
                        for summary, title, outlet, url, score in article_info_list:
                            if summary.strip().upper() != "SKIP":
                                state_issue_articles[state][issue].append((summary.strip(), title, outlet, url, score))
                pbar.update(1)
    return state_issue_articles


def clean_state_issue_summary(state_issue_summary):
    def clean_entry(entry):
        if isinstance(entry, str):
            return entry.replace('\u2022', '').replace('*', '').strip()
        return entry

    cleaned_data = {}
    for state, topics in state_issue_summary.items():
        cleaned_topics = {}
        for topic, entries in topics.items():
            cleaned_entries = []
            for entry in entries:
                if len(entry) == 5:
                    summary, title, outlet, url, score = entry
                elif len(entry) == 4:
                    summary, title, outlet, url = entry
                    score = None  # Assign a default
                else:
                    continue  # or raise an error if you prefer

                cleaned_entries.append((clean_entry(summary), title, outlet, url, score))

            cleaned_topics[topic] = cleaned_entries
        if cleaned_topics:
            cleaned_data[state] = cleaned_topics
    return cleaned_data


def create_hyperlink(paragraph, url, text, color=RGBColor(0x05, 0x63, 0xC1)):
    part = paragraph.part
    r_id = part.relate_to(url, docx.opc.constants.RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    hyperlink = OxmlElement('w:hyperlink')
    hyperlink.set(qn('r:id'), r_id)
    run = OxmlElement('w:r')
    run_pr = OxmlElement('w:rPr')
    c = OxmlElement('w:color')
    c.set(qn('w:val'), str(color))
    run_pr.append(c)
    u = OxmlElement('w:u')
    u.set(qn('w:val'), 'single')
    run_pr.append(u)
    run.append(run_pr)
    t = OxmlElement('w:t')
    t.text = text
    run.append(t)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)
    return hyperlink

def add_horizontal_line(doc):
    paragraph = doc.add_paragraph()
    p = paragraph._p  # access to XML
    pPr = p.get_or_add_pPr()
    pBdr = OxmlElement('w:pBdr')
    bottom = OxmlElement('w:bottom')
    bottom.set(qn('w:val'), 'single')
    bottom.set(qn('w:sz'), '6')       # thickness
    bottom.set(qn('w:space'), '1')    # space to text
    bottom.set(qn('w:color'), 'auto') # line color
    pBdr.append(bottom)
    pPr.append(pBdr)

def write_grouped_summary_by_state(state_issue_articles, output_path, issue_list):
    doc = Document()
    styles = doc.styles
    if 'Heading 1' not in styles:
        styles.add_style('Heading 1', WD_STYLE_TYPE.PARAGRAPH)
    if 'Heading 2' not in styles:
        styles.add_style('Heading 2', WD_STYLE_TYPE.PARAGRAPH)
    if 'Heading 3' not in styles:
        styles.add_style('Heading 3', WD_STYLE_TYPE.PARAGRAPH)

    link_style_name = 'LinkItemBullet'
    if link_style_name not in styles:
        style = styles.add_style(link_style_name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = styles['List Bullet']
        style.font.name = 'Calibri'
        style.font.size = Pt(10)
        p_fmt = style.paragraph_format
        p_fmt.left_indent = Inches(0.25)
        p_fmt.first_line_indent = Inches(-0.25)
        p_fmt.space_after = Pt(0)

    summary_style_name = 'SummaryItemBullet'
    if summary_style_name not in styles:
        style = styles.add_style(summary_style_name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = styles['List Bullet']
        style.font.name = 'Calibri'
        style.font.size = Pt(10)
        p_fmt = style.paragraph_format
        p_fmt.left_indent = Inches(0.5)
        p_fmt.first_line_indent = Inches(-0.25)
        p_fmt.space_after = Pt(10)

    doc.add_heading("Weekly Report: State-by-State Issues Summary", level=0)

    for state in sorted(state_issue_articles.keys()):
        doc.add_heading(state, level=1)

        state_issues = state_issue_articles[state]

        for issue_dict in issue_list:
            issue_name = issue_dict["name"]
            article_info_list = state_issues.get(issue_name, None)

            if article_info_list:
                doc.add_heading(issue_name, level=2)

                for summary, title, outlet, url, score in article_info_list:
                    p_link = doc.add_paragraph(style=link_style_name)
                    run = p_link.add_run()
                    run.bold = True
                    link_text = f"{title} ({outlet})" if outlet else title
                    create_hyperlink(p_link, url, link_text)

                    p_summary = doc.add_paragraph(style=summary_style_name)
                    p_summary.add_run(summary)

        # After finishing one state's issues, insert a page break
        doc.add_page_break()

    print(f"Saving state-by-state report to: {output_path}")
    doc.save(output_path)

from datetime import datetime

def write_grouped_summary_by_issue(state_issue_articles, output_path, issue_list):
    doc = Document()
    styles = doc.styles

    # Ensure heading styles exist
    if 'Heading 1' not in styles:
        styles.add_style('Heading 1', WD_STYLE_TYPE.PARAGRAPH)
    if 'Heading 2' not in styles:
        styles.add_style('Heading 2', WD_STYLE_TYPE.PARAGRAPH)
    if 'Heading 3' not in styles:
        styles.add_style('Heading 3', WD_STYLE_TYPE.PARAGRAPH)

    # Modify Heading 1 style
    heading1_style = styles['Heading 1']
    heading1_font = heading1_style.font
    heading1_font.size = Pt(16)
    heading1_font.color.rgb = RGBColor(0, 0, 0)

    # Modify Heading 2 style
    heading2_style = styles['Heading 2']
    heading2_font = heading2_style.font
    heading2_font.color.rgb = RGBColor(0, 0, 0)

    # Define custom bullet styles
    link_style_name = 'LinkItemBullet'
    if link_style_name not in styles:
        style = styles.add_style(link_style_name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = styles['List Bullet']
        style.font.name = 'Calibri'
        style.font.size = Pt(10)
        p_fmt = style.paragraph_format
        p_fmt.left_indent = Inches(0.25)
        p_fmt.first_line_indent = Inches(-0.25)
        p_fmt.space_after = Pt(0)

    summary_style_name = 'SummaryItemBullet'
    if summary_style_name not in styles:
        style = styles.add_style(summary_style_name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = styles['List Bullet']
        style.font.name = 'Calibri'
        style.font.size = Pt(10)
        p_fmt = style.paragraph_format
        p_fmt.left_indent = Inches(0.5)
        p_fmt.first_line_indent = Inches(-0.25)
        p_fmt.space_after = Pt(10)

    # Insert dynamic heading with today's date
    today_str = datetime.now().strftime("%B %d, %Y")
    doc.add_heading(f"State News: {today_str}", level=0)

    for issue_dict in issue_list:
        issue_name = issue_dict["name"]
        doc.add_heading(issue_name, level=1)
        issue_content_added = False
        for state in sorted(state_issue_articles.keys()):
            article_info_list = state_issue_articles[state].get(issue_name, None)
            if article_info_list:
                doc.add_paragraph(state, style='Heading 2')
                issue_content_added = True
                for summary, title, outlet, url, score in article_info_list:
                    p_link = doc.add_paragraph(style=link_style_name)
                    run = p_link.add_run()
                    run.bold = True
                    link_text = f"{title} ({outlet})" if outlet else title
                    create_hyperlink(p_link, url, link_text)

                    p_summary = doc.add_paragraph(style=summary_style_name)
                    p_summary.add_run(summary)
        
        if issue_content_added:
            add_horizontal_line(doc)
        else:
            doc.add_paragraph("No significant information found for this issue in the analyzed articles.")

    print(f"Saving report to: {output_path}")
    doc.save(output_path)
# === Run Script === #

if __name__ == "__main__":
    output_filepath = "./development/state_issue_summary.json"
    report_filepath = "./development/issue_weekly_report.docx"
    state_report_filepath = "./development/state_weekly_report.docx"
    print("🔍 Analyzing state summary dataset...")
    state_issue_summary = analyze_issues_parallel(df, ISSUE_LIST)
    state_issue_summary = clean_state_issue_summary(state_issue_summary)
    print(f"💾 Saving intermediate JSON summary to: {output_filepath}")
    with open(output_filepath, 'w') as f:
        json.dump(state_issue_summary, f, indent=4)
    print("📝 Writing report...")
    write_grouped_summary_by_issue(state_issue_summary, report_filepath, ISSUE_LIST)
    state_report_filepath = "./development/state_weekly_report.docx"
    print(f"✅ Report generated: {report_filepath}")
    print("📝 Writing state-by-state report...")
    write_grouped_summary_by_state(state_issue_summary, state_report_filepath, ISSUE_LIST)
    print(f"✅ State-by-state report generated: {state_report_filepath}")
        # 📄 Export to CSV
    print("💾 Writing CSV summary to: ./uploads/state_summary.csv")
    csv_rows = []
    for state, topics in state_issue_summary.items():
        for topic, entries in topics.items():
            for entry in entries:
                if len(entry) >= 4:
                    summary, title, outlet, url = entry[:4]
                    csv_rows.append({
                        "state": state,
                        "topic": topic,
                        "outlet": outlet,
                        "headline": title,
                        "summary": summary,
                        "url": url
                    })
    csv_df = pd.DataFrame(csv_rows)
    csv_df.to_csv("./uploads/state_summary.csv", index=False)
    print("✅ CSV summary written to ./uploads/state_summary.csv")
    # --------------------------
    # 6) Save + timestamp
    # --------------------------
    tsUse = {"timestamp": timestamp, "entries": int(csv_df.shape[0])}
    tsPath = "./static/stateSummary.json"
    gf.append_to_json_file(tsPath, tsUse)

def unload_ollama_model(model="mistral-nemo"):
    try:
        requests.post(
            "http://localhost:11434/api/generate",
            json={
                "model": model,
                "prompt": "",
                "stream": False,
                "keep_alive": 0
            },
            timeout=30
        )
        print(f"🛑 Unloaded Ollama model: {model}")
    except Exception as e:
        print(f"Could not unload Ollama model: {e}")


unload_ollama_model("mistral-nemo")
    

