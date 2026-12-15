#INCLUDES INTEREST FUNCTION AND SENTIMENT FUNCTION 
#THIS IS A REFACTORING OF WHAT IS NOW aiFunctOld042826, which should be found in "development"

import ollama
import os
import csv
import tempfile
import time
import pandas as pd
import re
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional, Callable
from urllib.parse import urlparse
from tqdm import tqdm
from getFunc import read_rejection_history
from safe_files import write_csv_atomic

OLLAMA_RESPONSE_TIMEOUT_SECONDS = 120

# Setup logging for verbose failure reporting
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

def append_reject_df(df: pd.DataFrame, filepath: str):
    """
    Immediately append rejected articles to the reject file.

    This function is designed for incremental persistence so that each
    rejection is saved as soon as it is classified. It does NOT reread
    and rewrite the entire reject file on every call.

    Deduplication and 30-day cleanup are handled once at the beginning
    of ai_filter_engine().
    """
    if df.empty:
        return

    try:
        df = df.copy()

        # Normalize date
        if 'date' not in df.columns:
            df['date'] = datetime.now(timezone.utc)

        df['date'] = pd.to_datetime(df['date'], errors='coerce', utc=True)

        # If an article has no usable date, use the current time
        df['date'] = df['date'].fillna(
            pd.Timestamp(datetime.now(timezone.utc))
        )

        # Ensure destination directory exists
        directory = os.path.dirname(filepath)
        if directory:
            os.makedirs(directory, exist_ok=True)

        # Match the on-disk column order. RSS and state-news records have different schemas.
        file_exists = os.path.exists(filepath) and os.path.getsize(filepath) > 0
        if file_exists:
            with open(filepath, encoding='utf-8-sig', newline='') as handle:
                existing_columns = next(csv.reader(handle))
            new_columns = [column for column in df.columns if column not in existing_columns]
            if new_columns:
                # Expand the header once when a new source introduces additional fields.
                columns = existing_columns + new_columns
                existing_df = read_rejection_history(filepath)
                existing_df = existing_df.reindex(columns=columns, fill_value='')
                temporary_path = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode='w', encoding='utf-8', newline='',
                        dir=os.path.dirname(os.path.abspath(filepath)),
                        prefix=os.path.basename(filepath) + '.', suffix='.tmp', delete=False
                    ) as temporary:
                        temporary_path = temporary.name
                        existing_df.to_csv(temporary, index=False)
                    os.replace(temporary_path, filepath)
                finally:
                    if temporary_path and os.path.exists(temporary_path):
                        os.remove(temporary_path)
                existing_columns = columns
                logging.info(f"Expanded rejection schema for {filepath}: {len(columns)} columns.")
            df = df.reindex(columns=existing_columns, fill_value='')

        df.to_csv(
            filepath,
            mode='a',
            header=not file_exists,
            index=False
        )

    except Exception as e:
        logging.exception(f"Failed to append rejection to {filepath}: {e}")


def ai_filter_engine(
    articles: List[Dict],
    prompt_template: Callable[[str, str, str, str], str],
    model: str = "qwen3:8b",
    reject_path: str = "./masterdata/rejected.csv",
    *, on_decision=None, should_stop=None, always_accept=None, response_parser=None,
) -> List[Dict]:
    """
    Core execution engine for AI filtering.

    Improvements:
      - Loads previously rejected URLs before processing.
      - Removes rejected records older than 30 days.
      - Deduplicates the reject file once at startup.
      - Skips URLs that have already been rejected.
      - Immediately persists each new rejection.
      - Does NOT mark Ollama/API failures as rejected, allowing them
        to be retried on the next run.
      - An optional always_accept rule overrides AI and cached rejections.
    """

    review_started = time.perf_counter()
    interested = []
    rejected_links = set()
    rejected_count = 0
    failed_count = 0
    client = ollama.Client(timeout=OLLAMA_RESPONSE_TIMEOUT_SECONDS)

    # ---------------------------------------------------------
    # Load, clean, and deduplicate existing rejection history
    # ---------------------------------------------------------

    if os.path.exists(reject_path):
        try:
            existing_df = read_rejection_history(reject_path)
            recovered = existing_df.attrs.get('recovered_rows', 0)
            if recovered:
                logging.warning(f"{reject_path}: Recovered {recovered} legacy state-news rejection rows.")

            if not existing_df.empty:

                # Normalize dates
                if 'date' in existing_df.columns:
                    existing_df['date'] = pd.to_datetime(
                        existing_df['date'],
                        errors='coerce',
                        utc=True
                    )

                    cutoff_date = datetime.now(timezone.utc) - timedelta(days=30)

                    existing_df = existing_df[
                        existing_df['date'].notna() &
                        (existing_df['date'] >= cutoff_date)
                    ]

                # Deduplicate by URL
                if 'link' in existing_df.columns:
                    existing_df['link'] = (
                        existing_df['link']
                        .fillna('')
                        .astype(str)
                        .str.strip()
                    )

                    existing_df = existing_df[
                        existing_df['link'] != ''
                    ]

                    existing_df.drop_duplicates(
                        subset=['link'],
                        keep='last',
                        inplace=True
                    )

                    rejected_links = set(existing_df['link'])

                # Rewrite once with cleaned/trimmed data
                directory = os.path.dirname(reject_path)
                if directory:
                    os.makedirs(directory, exist_ok=True)

                write_csv_atomic(existing_df, reject_path)

            logging.info(
                f"{reject_path}: Loaded {len(rejected_links)} previously rejected URLs "
                f"from the last 30 days."
            )

        except Exception as e:
            logging.error(
                f"Could not load existing reject file {reject_path}: {e}"
            )

    # ---------------------------------------------------------
    # Remove articles that have already been rejected
    # ---------------------------------------------------------

    articles_to_review = []
    skipped_count = 0

    for article in articles:

        link = str(article.get('link', '') or '').strip()

        if link and link in rejected_links and not (always_accept and always_accept(article)):
            skipped_count += 1
            if on_decision:
                on_decision(article, "rejected")
            continue

        articles_to_review.append(article)

    logging.info(
        f"{reject_path}: Received {len(articles)} articles. "
        f"Skipping {skipped_count} previously rejected articles. "
        f"Processing {len(articles_to_review)} articles using {model}..."
    )

    # ---------------------------------------------------------
    # AI review
    # ---------------------------------------------------------

    for article in tqdm(articles_to_review, desc=f"AI Review ({os.path.basename(reject_path)})"):
        if should_stop and should_stop():
            break
        if always_accept and always_accept(article):
            interested.append(article)
            logging.info(f"{reject_path}: Automatically accepted by source rule: {article.get('link') or article.get('url')}")
            if on_decision:
                on_decision(article, "accepted")
            continue
        outcome = "failed"

        name = article.get('name', '')
        outlet = article.get('outlet', 'Unknown')
        title = article.get('title', 'No Title')
        desc = article.get('description', article.get('summary', 'No Description'))

        prompt = prompt_template(name, outlet, title, desc)

        try:
            logging.info(
                f"{reject_path}: Reviewing {title[:80]!r}, "
                f"url={article.get('link', '')}, "
                f"response timeout={OLLAMA_RESPONSE_TIMEOUT_SECONDS}s."
            )
            response = client.generate(
                model=model,
                prompt=prompt,
                options={
                    'temperature': 0,
                    'stream': False
                }
            )

            answer_raw = response.get("response", "").strip()
            if response_parser is not None:
                answer_raw = response_parser(article, answer_raw)
            answer = answer_raw.lower()

            # Normalize common model variants
            answer = re.sub(r"[^a-z\s_-]", "", answer)
            answer = answer.replace("_", " ").replace("-", " ")
            answer = re.sub(r"\s+", " ", answer).strip()

            # -------------------------------------------------
            # INTERESTED
            # -------------------------------------------------

            if answer == "interested":
                outcome = "accepted"

                interested.append(article)

                print(
                    "++++ Interested in ++++ ",
                    article.get("title", "No Title")
                )

            # -------------------------------------------------
            # NOT INTERESTED
            # -------------------------------------------------

            elif answer == "not interested":
                outcome = "rejected"

                rejected_count += 1
                # Immediately persist this rejection
                append_reject_df(
                    pd.DataFrame([article]),
                    reject_path
                )

                # Add URL to our in-memory set so duplicate URLs
                # encountered later in this same run can be skipped
                link = str(article.get('link', '') or '').strip()

                if link:
                    rejected_links.add(link)

                print(
                    "---- Not interested in ---- ",
                    article.get("title", "No Title")
                )

            # -------------------------------------------------
            # UNEXPECTED MODEL RESPONSE
            # -------------------------------------------------

            elif response_parser is not None and answer == 'exclude':
                # The opt-in caller persists these exclusions in its versioned audit.
                # Keep them out of legacy relevance caches so disabling the policy rolls back cleanly.
                outcome = 'rejected'
                rejected_count += 1
            elif response_parser is not None and answer == 'defer':
                failed_count += 1
                logging.info('Uncertain screening response retained for further review: %s', title[:80])
            else:

                outcome = "rejected"
                rejected_count += 1
                logging.warning(
                    f"Unexpected filter response for "
                    f"'{title[:80]}': {answer_raw!r}. "
                    "Defaulting to rejected."
                )

                # Preserve your existing behavior:
                # unexpected model answers count as rejected.
                append_reject_df(
                    pd.DataFrame([article]),
                    reject_path
                )

                link = str(article.get('link', '') or '').strip()

                if link:
                    rejected_links.add(link)

        # -----------------------------------------------------
        # PROCESSING / OLLAMA FAILURE
        # -----------------------------------------------------

        except Exception as e:

            failed_count += 1
            logging.error(
                f"Failed to process article '{title[:80]}': {e}. "
                "Article will NOT be marked rejected and can be "
                "retried on the next run."
            )

            # Important:
            # Do NOT write this article to rejected.csv.
            # It will therefore remain eligible for processing
            # during the next run.

        # Keep checkpoint failures outside the model error handler: a failed
        # durable save must fail the update rather than discard its decision.
        if on_decision:
            on_decision(article, outcome)

    logging.info(
        f"{reject_path}: AI filter complete. "
        f"Reviewed={len(articles_to_review)}, accepted={len(interested)}, "
        f"rejected={rejected_count}, failed={failed_count}, "
        f"cached={skipped_count}, elapsed={time.perf_counter() - review_started:.1f}s."
    )
    return interested

# --- PROMPT DEFINITIONS (Preserving your exact logic) ---

def prompt_c2es(name, outlet, title, desc):
    return f"""/no_think
    You are a the Executive Director of the Center for Climate and Energy Solutions. The following text represents recent media coverage. Please review the title and description and let me know if it sounds like a news story you would be interested in or not. You're most interested in stories at the intersection of business and the environment, and are primarily focused on stories relating to environmental policy, especially as relates to clean energy, clean jobs, and tax credits to incentivize pro-environmental consumer behavior. 

        Website: {outlet}
        Title: {title}
        Description: {desc}

        Respond with only one word: 'interested' or 'not interested'.
        """

def prompt_cef(name, outlet, title, desc):
    return f"""/no_think
        You are the Executive Director of the Coalition for Education Funding (CEF).
        Your task is to act as a **CRITICAL GATEKEEPER** for daily news, filtering out all but the most **ESSENTIAL, RELEVANT, AND ACTIONABLE** articles concerning K-12 school finance.

        **FOCUS AREAS (Strict Inclusion Criteria):**
        1.  **Legislative Action (Federal/State):** Specific details on proposed, debated, or passed legislation (including budget bills and appropriations) in the U.S. Congress, State legislatures, or local government that directly relates to public school funding.
        2.  **Budget Crises & Impact:** Stories detailing *specific, current struggles* of K-12 districts (schools, teachers, programs) due to budget shortfalls, funding cuts, staffing challenges or resource allocation issues. This could include school closures, staffing reductions and program suspensions, among other things.
        3.  **Advocacy & Legal Challenges:** High-profile news regarding litigation, major protests, or advocacy campaigns specifically targeting the equity or adequacy of funding formulas.
        4.  **Taxation & Revenue:** News on specific tax measures or state/local revenue proposals that have a direct, non-speculative impact on school budgets.

        **FILTRATION CRITERIA (Strict Exclusion Criteria):**
        * **DO NOT INCLUDE:** General education reform debates, curriculum changes, private school/charter school management stories (unless related to public funding diversion), *speculative* or long-term economic forecasts, or news related *only* to colleges/universities.
        * **FOCUS:** The article must be primarily about **school funding, school budgets or school staffing.**

        **ARTICLE TO REVIEW:**
        Website: {outlet}
        Title: {title}
        Description: {desc}

        **RESPONSE:**
        Based *strictly* on the above criteria, does this article warrant immediate attention for our advocacy work? Respond with only one word: 'interested' or 'not interested'.
        """

def prompt_immigration(name, outlet, title, desc):
    return f"""/no_think
        You are a the Executive Director of an organization that opposes the Trump Administration's immigration policies. The following text represents recent media coverage. Please review the title and description and let me know if it sounds like a news story you would be interested in or not. You're most interested in stories about what Congress or the Trump Administration is doing about immigration, but also how immigration policy is being criticized. You're also interested in court cases or litigation about immigration policy, as well as human rights issues surrounding immigration policy. You are never interested in job postings of any kind.

        Website: {outlet}
        Title: {title}
        Description: {desc}

        Respond with only one word: 'interested' or 'not interested'.
        """

def prompt_joly(name, outlet, title, desc):
    return f"""/no_think
        You are a highly selective former Fortune 50 CEO who now advises the senior leadership of major global companies on business strategy, operational excellence, and organizational leadership.

        Your task is to act as a **STRATEGIC FILTER**, only selecting articles that contain **actionable lessons, major precedents, or critical shifts** in corporate leadership, strategy, or operations.

        Follow these rules:
        Only include articles from reputable outlets: 
            1. Tier 1 (strongly preferred): WSJ, Bloomberg, Reuters, NYT, Financial Times, Fortune, Forbes, CNBC, Fast Company, Axios, Barron’s, BBC, Wired, TechCrunch, The Economist, HBR, Business Insider, Skift. 
            2. Tier 2 (acceptable): Yahoo Finance, Seeking Alpha, MarketWatch, Retail Dive, Healthcare Dive, MedTech Dive, Fierce Pharma, Fierce Biotech, Morningstar, Progressive Grocer, Grocery Dive, MassDevice, Adweek.

        Automatically exclude the following outlets/websites: 
        Reddit, LinkedIn, YouTube, Reuters Connect sports wire copy, Morningstar fund fact sheets, GuruFocus, SimplyWallSt, MarketScreener, TradingView, Benzinga, TheStreet, Zacks, StockTitan, MarketBeat, TipRanks, and anything that is not a legitimate news publication.

        **FOCUS AREAS (Strict Inclusion Criteria):**
        1.  **Strategic Shifts:** Reports on significant, *non-routine* changes in a major company's business model, market focus, divestitures, or entry into new major sectors.
        2.  **Leadership & Culture:** News detailing high-profile CEO/C-suite succession, major corporate scandals (for lessons in crisis management), or successful/failed large-scale organizational culture transformations.
        3.  **Performance & Outlook:** Detailed analysis of **quarterly/annual earnings reports** or guidance that reveals clear strategic success, operational failure, or shifts in a whole industry's health.

        **FILTRATION CRITERIA (Strict Exclusion Criteria):**
        * **DO NOT INCLUDE:** Stock price movements, simple investment tips, merger/acquisition rumors (only confirmed deals with clear strategic rationale), purely local news, or generic market sentiment reports.
        * **FOCUS:** The article must be about **strategic decision-making or C-suite/Board level issues** that contain deep, transferrable lessons for other major corporations.

        **ARTICLE TO REVIEW:**
        Website: {outlet}
        Title: {title}
        Description: {desc}

        **RESPONSE:**
        Based *strictly* on the above criteria, does this article contain a critical, high-level business or leadership lesson? Respond with only one word: 'interested' or 'not interested'.
        """

def prompt_krantz(name, outlet, title, desc):
    return f"""/no_think

    You are an expert media analyst monitoring news coverage on civil justice, legal affordability, and consumer economic distress for a communications dashboard.

    Determine if this story should be retained based on the following criteria:

    1. OVERRIDE RULE:
    - ALWAYS ACCEPT any story where Search Name is "Sheldon Krantz", regardless of topic.

    2. GEOGRAPHIC & SOURCE QUALIFIER:
    - Must be centered on the United States civil legal system, US housing/debt trends, or US consumer policy.
    - OR originate from top-tier global outlets covering major international legal/economic shifts (e.g., The Economist, BBC, Reuters, Financial Times). Reject niche or non-US hyper-local news outside these exceptions.

    3. CONTENT THEMES (Must meet at least ONE):
    - Civil Legal System Accessibility: Legal aid, pro bono, self-represented litigants (pro se), civil right to counsel, or court access barriers.
    - Legal Consequences of Consumer Hardship: Debt collection lawsuits, default judgments, wage garnishment, evictions, foreclosures, or consumer bankruptcy.
    - Legal Industry & Regulatory Reform: Unbundled legal services, licensed paralegals/paraprofessionals, regulatory sandboxes, AI legal assistance, flat-fee/subscription legal aid, or billable rates/legal costs.

    4. EXCLUSIONS:
    - REJECT pure macroeconomics (e.g., general inflation reports, Fed rate hikes, broad stock market updates, retail spending) UNLESS directly tied to civil litigation, court enforcement, or legal representation access.
    - REJECT irrelevant legal coverage (e.g., criminal prosecution, high-profile corporate M&A, white-collar crime, political scandal) that does not impact civil justice access.

    Search Name: {name}
    Media Outlet: {outlet}
    Title: {title}
    Description: {desc}
    
    Respond with only one word: 'interested' or 'not interested'.
    """

def prompt_nflps(name, outlet, title, desc):
    return f"""/no_think
        You are an expert media analyst who is the head of communications for the NFL Physicians Society (NFLPS). You are responsible for identifying news stories related to your organization as well as stories related to health/mental health/injuries in the NFL from top-tier and highly credible media sources. The following text represents recent media coverage. Please review the text and respond whether or not it sounds like a story the NFLPS would be interested in or not. You're not interested in news from gambling or fantasy sports outlets, just top-tier, highly-credible main-stream media outlets. 

        Media Outlet: {outlet}
        Title: {title}
        Description: {desc}

        Respond with only one word: 'interested' or 'not interested'.
        """

def prompt_shipping(name, outlet, title, desc):
    return f"""/no_think
        You are the Chief Communications Officer (CCO) for the Environmental Defense Fund (EDF).

        Your task is to act as a **CRITICAL GATEKEEPER** for daily news, filtering out all but the most **relevant** articles on maritime shipping industry vis-a-vis environmental policy.

        **FOCUS AREAS (Strict Inclusion Criteria):**
        1.  **Direct Policy/Regulation:** News focusing on specific actions, meetings, or decisions by the International Maritime Organization (IMO) or national/regional government bodies related to shipping emissions and policy.
        2.  **Sustainable Fuel Deployment:** Specific updates on the adoption, technology, or investment in *Sustainable Maritime Fuels* (e.g., green methanol, ammonia, hydrogen, certified biofuels), focusing on large-scale impact.
        3.  **High-Profile Advocacy/Industry Action:** Major public announcements, campaigns, or significant industry-wide commitments directly impacting environmental policy in the maritime sector.

        **FILTRATION CRITERIA (Strict Exclusion Criteria):**
        ***DO NOT INCLUDE:** General market reports, stock announcements, unrelated supply chain logistics, simple financial updates, or stories obviously not connecting maritime shipping with environmental policy/regulation.

        **ARTICLE TO REVIEW:**
        Website: {outlet}
        Title: {title}
        Description: {desc}

        **RESPONSE:**
        Based *strictly* on the above criteria, does this article warrant attention? Respond with only one word: 'interested' or 'not interested'.
        """

def prompt_tricare(name, outlet, title, desc):
    return f"""/no_think
        You are the senior leader overseeing all strategic communications for TRICARE, the Defense Health Agency (DHA), and the Military Health System (MHS).

        Your task is to act as a **CRITICAL COMMUNICATIONS FILTER**, selecting only content that requires **immediate awareness, response, or strategic planning** related to TRICARE, DHA, or MHS.

        **HIGHEST-PRIORITY SOURCE RULE:** Always respond 'interested' for posts from Reddit (www.reddit.com or reddit.com). Leadership wants all Reddit coverage collected by this TRICARE tracker, including personal experiences, questions, complaints, and discussions. This rule overrides every inclusion and exclusion criterion below, even when the title or description is brief or unclear.

        **FOCUS AREAS (Strict Inclusion Criteria):**
        1.  **Policy & Congressional Action:** News detailing *specific* proposed or passed legislation, GAO reports, DoD directives, or significant policy changes affecting TRICARE benefits, budget, or operations.
        2.  **Reputation & Crisis:** Any news (including social media, especially from **reddit.com**) reporting on system failures, public dissatisfaction, major legal action, or negative sentiment that could impact public trust in TRICARE/DHA.
        3.  **Media & Military News:** Substantive reporting from key military, veteran, or authoritative national news outlets regarding TRICARE/DHA/MHS.
        4.  **Operational Announcements:** Content detailing new programs, benefit changes, provider network shifts, or major public-facing announcements *from* TRICARE/DHA itself.

        **FILTRATION CRITERIA (Strict Exclusion Criteria):**
        * **MANDATORY EXCLUSION:** Filter out **all** job postings (e.g., careerbuilder, ziprecruiter), online quizzes (e.g., examlex, brainly), generic advertisements (e.g., cars/trucks), earnings reports, and content from irrelevant/low-quality sites (e.g., **www.aol.com**).

        **ARTICLE TO REVIEW:**
        Website: {outlet}
        Title: {title}
        Description: {desc}

        **RESPONSE:**
        Apply the Reddit source rule first: Reddit posts must receive 'interested'. For other sources, apply the inclusion and exclusion criteria above. Respond with only 'interested' or 'not interested'.
        """

# --- REFACTORED MAIN FUNCTIONS ---

def c2es_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_c2es, "qwen3:8b", "./masterdata/c2esNo.csv", **options)

def cef_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_cef, "qwen3:8b", "./masterdata/cefNo.csv", **options)

def immigration_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_immigration, "qwen3:8b", "./masterdata/immigrationNo.csv", **options)

def joly_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_joly, "qwen3:8b", "./masterdata/jolyNo.csv", **options)

def krantz_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_krantz, "qwen3:8b", "./masterdata/krantzNo.csv", **options)

def nflps_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_nflps, "qwen3:8b", "./masterdata/nflpsNo.csv", **options)

def shipping_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_shipping, "qwen3:8b", "./masterdata/shippingNo.csv", **options)

def tricare_always_accept(article: Dict) -> bool:
    """Identify Reddit URLs for TRICARE's unconditional source rule."""
    link = str(article.get("link") or article.get("url") or "").strip()
    try:
        parsed = urlparse(link)
        return parsed.scheme in ("http", "https") and parsed.hostname in ("www.reddit.com", "reddit.com")
    except ValueError:
        return False


def tricare_interest_filter(articles: List[Dict], **options) -> List[Dict]:
    return ai_filter_engine(articles, prompt_tricare, "qwen3:8b", "./masterdata/TricareNo.csv",
                            always_accept=tricare_always_accept, **options)

###############################################################
# --- Sentiment Analysis --- 
###############################################################

# --- Sentiment Analysis Engine ---

def ai_sentiment_engine(
    items: List[Dict], 
    prompt_template: Callable[[str], str], 
    model: str = "qwen3:8b",
    strict: bool = False,
) -> List[int]:
    """
    Processes sentiment across a list of dictionaries.
    Returns only sentiment values: -1, 0, or 1.
    """
    sentiments = []
    client = ollama.Client(timeout=OLLAMA_RESPONSE_TIMEOUT_SECONDS)
    
    logging.info(f"Analyzing sentiment for {len(items)} items using {model}...")

    for item in tqdm(items, desc="Sentiment Analysis"):
        text_to_analyze = f"{item.get('title', '')} {item.get('description', '')}".strip()
        
        if not text_to_analyze:
            sentiments.append(0)
            continue

        prompt = prompt_template(text_to_analyze)
        
        try:
            response = client.generate(
                model=model,
                prompt=prompt,
                options={
                    "temperature": 0,
                    "stream": False
                }
            )
            
            raw_output = response["response"].strip()
            match = (re.fullmatch(r"-1|0|1", raw_output) if strict else
                     re.search(r"(-?1|0)", raw_output.replace('"', '').replace("'", "")))
            
            if match:
                sentiments.append(int(match.group()))
            else:
                logging.warning(f"Could not parse sentiment from: {raw_output}. Defaulting to 0.")
                sentiments.append(0)
                
        except Exception as e:
            logging.error(f"Sentiment analysis failed for item: {e}")
            sentiments.append(0)
            
    return sentiments

# --- Sentiment Prompt Templates ---

def sentiment_prompt_tricare(text: str) -> str:
    return f"""
    You are an expert sentiment analyst focusing on public discourse surrounding 
    the Military Health System (MHS), TRICARE, the Defense Health Agency (DHA), 
    and TRICARE regional contractors (e.g., Humana, TriWest).

    **OBJECTIVE:** Analyze the primary sentiment of the following text as it relates 
    specifically to MHS, TRICARE, DHA, or their contractors.

    **SENTIMENT DEFINITIONS:**
    * **-1 (Negative):** Explicit criticism, reporting system failures, expressing user dissatisfaction, or discussing funding cuts related to TRICARE/DHA/MHS or their contractors (e.g., Humana, TriWest).
    * **+1 (Positive):** Praising benefits, reporting successful program launches, expressing high user satisfaction, or detailing new service expansions.
    * **0 (Neutral):** Objective reporting of facts, general news without emotional tone, job postings, technical documentation, or reports of fraud/legal issues (which are negative for the perpetrator, but neutral for the MHS system itself).

    **INSTRUCTION:** Based *strictly* on the definitions above, analyze the sentiment of the text.
    
    Text: '{text}'
    
    **OUTPUT FORMATTING:**
    Respond with **ONLY** the single number: -1, 0, or 1. Do not include any other text, quotes, or explanation.
    """

# --- Refactored Sentiment Functions ---

def tricare_sentiment_analysis(articles: List[Dict]) -> List[Dict]:
    """Applies TRICARE-specific sentiment to a list of articles."""
    from tricare_sources import config, target_sentiment_prompt
    if config().get('target_sentiment', False):
        items = [dict(row, description=(row.get('text') or row.get('description') or '')[:12000])
                 for row in articles]
        return ai_sentiment_engine(items, target_sentiment_prompt, strict=True)
    return ai_sentiment_engine(articles, sentiment_prompt_tricare)
