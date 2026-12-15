# collecting all the different functions to handle pulling and processing the news 
# probably not the most sensible, but you're putting these functions in alphabetical order 

import requests
from bs4 import BeautifulSoup
from urllib.parse import urlparse
import feedparser
import pandas as pd
import html
from tqdm import tqdm
from datetime import datetime, timedelta, timezone
import os
import sys
import json
import csv
import time
from process_limits import run_worker
from safe_files import atomic_text_file, write_csv_atomic
from email_safety import restricted_url, passive_row, local_article, guarded_get

FEED_DEADLINE_SECONDS = 30


def fetch_feed_entries(url):
    """Skip a broken feed without holding up other feeds or losing retryability."""
    started = time.monotonic()
    print(f"Fetching feed {url} (deadline={FEED_DEADLINE_SECONDS}s)", flush=True)
    try:
        entries = run_worker("feed", url, FEED_DEADLINE_SECONDS)["entries"]
        print(f"Feed complete: entries={len(entries)}, elapsed={time.monotonic() - started:.1f}s", flush=True)
        return entries
    except Exception as error:
        print(f"Feed failed after {time.monotonic() - started:.1f}s: {url}: {error}; continuing.", flush=True)
        return []

now = datetime.now()
timestamp = now.isoformat()

#helper to clean up the URLS - This is specifically to address the issue where YouTube was redirecting to nothing: 
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse, unquote

TRACKING_PARAMS = {
    "ct",
    "cad",
    "oc",
    "ceid",
    "hl",
    "gl",
    "ved",
    "usg",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_name",
    "utm_cid",
    "utm_reader",
    "rss",
}

def clean_google_news_url(link: str) -> str:
    """
    Clean Google News / RSS URLs without breaking valid destination URLs.

    Handles:
    - Google-style wrapped URLs with ?url= or &url=
    - tracking parameters like ct, cad, ved, utm_*
    - preserves real query params needed by the destination site
    """
    if not link:
        return link

    link = link.strip()

    if restricted_url(link):
        return link  # Never unwrap or normalize opaque tracking tokens.

    # Repeatedly unwrap if Google (or another feed) nests ?url=
    # Example:
    # https://news.google.com/rss/articles/...?...&url=https://example.com/story?id=1&ct=...
    for _ in range(3):
        if restricted_url(link):
            return link
        parsed = urlparse(link)
        query = parse_qs(parsed.query)

        if "url" in query and query["url"]:
            # Use the embedded target URL
            link = unquote(query["url"][0])
        else:
            break

    parsed = urlparse(link)
    query = parse_qs(parsed.query)

    # Remove tracking params safely without truncating the URL
    cleaned_query = {
        k: v for k, v in query.items()
        if k.lower() not in TRACKING_PARAMS
    }

    # Rebuild URL
    cleaned = urlunparse((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        parsed.params,
        urlencode(cleaned_query, doseq=True),
        parsed.fragment,
    ))

    return cleaned

#append the log so we can track how many new entries we're getting with each run 
def append_to_json_file(tsPath, new_data):
    """Appends new data to a JSON file, or creates and writes if the file does not exist."""
    # Step 1: Read existing data (if the file exists)
    if os.path.exists(tsPath):
        with open(tsPath, 'r') as json_file:
            try:
                tsUse = json.load(json_file)  # Load existing content
            except json.JSONDecodeError:
                tsUse = []  # If the file is empty or invalid, start fresh
    else:
        tsUse = []
    # Step 2: Append new data (assuming tsUse is a list)
    if isinstance(tsUse, dict):  # Convert dict to list if needed
        tsUse = [tsUse]
    
    tsUse.append(new_data)
    # Step 3: Write updated data back to file
    with atomic_text_file(tsPath) as json_file:
        json.dump(tsUse, json_file, indent=4)

#function to clean up the string to remove HTML tags and special characters 
def clean_and_convert_to_utf8(html_string):
    """
    Removes <b> tags, unescapes HTML entities, and converts to UTF-8.

    Args:
        html_string (str): The HTML string to process.

    Returns:
        str: The cleaned and UTF-8 encoded string.
    """
    try:
        # 1. Remove <b> tags using BeautifulSoup
        soup = BeautifulSoup(html_string, "html.parser")
        for b_tag in soup.find_all("b"):
            b_tag.unwrap()  # Removes the tag but keeps the inner content
        # 2. Unescape HTML entities
        unescaped_text = html.unescape(str(soup)) # Convert soup back to string.
        # 3. Convert to UTF-8, handling potential encoding issues
        utf8_string = unescaped_text.encode('utf-8', errors='replace').decode('utf-8')
        return utf8_string
    except Exception as e:
        print(f"Error processing string: {e}")
        # return None

#remove articles already identified before passing to get_link_preview
def read_rejection_history(filepath):
    """Read rejection records, recovering the known legacy state-news column order."""
    state_columns = [
        'id', 'name', 'published', 'outlet', 'title', 'authors', 'category',
        'market', 'categoryorder', 'articleorder', 'url', 'description', 'text',
        'image', 'error', 'sentiment', 'firstEyes', 'link', 'date'
    ]
    csv.field_size_limit(100_000_000)
    records = []
    recovered = 0
    with open(filepath, encoding='utf-8-sig', newline='') as handle:
        reader = csv.reader(handle)
        columns = next(reader, None)
        if not columns:
            raise pd.errors.EmptyDataError(f"No rejection header in {filepath}")
        for raw in reader:
            if not raw:
                continue
            is_state_record = (
                len(raw) == len(state_columns)
                and raw[10].startswith(('https://', 'http://'))
                and raw[10] == raw[17]
            )
            if is_state_record:
                # Only recover this layout when its publication and rejection dates validate.
                datetime.fromisoformat(raw[2].replace('Z', '+00:00'))
                datetime.fromisoformat(raw[18].replace('Z', '+00:00'))
                record = dict(zip(state_columns, raw))
                if columns != state_columns:
                    recovered += 1
            elif len(raw) <= len(columns):
                record = dict(zip(columns, raw))
            else:
                raise ValueError(f"Unrecognized rejection row with {len(raw)} fields in {filepath}")
            records.append(record)
    all_columns = columns + [column for column in state_columns if column not in columns] if recovered else columns
    result = pd.DataFrame(records, columns=all_columns).fillna('')
    result.attrs['recovered_rows'] = recovered
    return result


def deduplicate_list_with_dataframe(list_of_dicts, dataframe_path, url_key='url', link_column='link'):
    """
    Deduplicates a list of dictionaries against a pandas DataFrame based on URL matching.
    Checks if the dataframe file exists before attempting deduplication.
    Args:
        list_of_dicts: A list of dictionaries, where each dictionary contains a URL.
        dataframe_path: The file path to the pandas DataFrame CSV file.
        url_key: The key in the dictionaries that holds the URL.
        link_column: The name of the DataFrame column that holds the URLs.
    Returns:
        A new list of dictionaries with duplicates removed, or the original list if the file doesn't exist.
    """
    if not os.path.exists(dataframe_path):
        print(f"DataFrame file not found at: {dataframe_path}. Skipping deduplication.")
        return list_of_dicts
    try:
        started = time.perf_counter()
        if link_column == 'link':
            dataframe = read_rejection_history(dataframe_path)
            recovered = dataframe.attrs.get('recovered_rows', 0)
            if recovered:
                print(f"Recovered {recovered} legacy rejection rows while reading {dataframe_path}.")
        else:
            # Full-text archives can be hundreds of MB; only URL data is needed here.
            dataframe = pd.read_csv(dataframe_path, usecols=[link_column])
        dataframe_links = set(dataframe[link_column].astype(str))
        deduplicated_list = [
            item for item in list_of_dicts if item.get(url_key) not in dataframe_links
        ]
        print(
            f"Deduplication against {dataframe_path}: input={len(list_of_dicts)}, "
            f"removed={len(list_of_dicts) - len(deduplicated_list)}, "
            f"remaining={len(deduplicated_list)}, elapsed={time.perf_counter() - started:.1f}s."
        )
        return deduplicated_list
    except (FileNotFoundError, pd.errors.EmptyDataError, Exception) as e:
        print(f"Error reading {dataframe_path}: {e}. Skipping deduplication.")
        return list_of_dicts

def filter_entries_by_link(entries):
    """
    Filters out entries if the "link" key contains any strings from filter_list.

    Args:
        entries: A list of dictionaries, each potentially containing a "link" key.

    Returns:
        A list of dictionaries with entries whose "link" does NOT include any of the filter strings.
    """
    filter_list = (
        "www.aol.com", "talents.studysmarter.co.uk", "recruiting.paylocity.com", "www.rcjobs.com",
        "www.ziprecruiter.com", "highburyford.com", "clearedcareers.com", 
        "hmtbdg.solutions", "dailyremote.com", "www.newsnow.com", 
        "brainly.com", "www.glassdoor.com", "dispensingfreedom.com", 
        "www.pravda.ru", "myworkdayjobs.com", "rocketcitynow.com", "realestate.com.au", "www.marketdataforecast.com", "www.jobleads.com", "www.indeed.com", "stocktitan.net", "www.indexbox.io"
    )
    filtered_entries = []
    for entry in entries:
        link = entry.get("link", "").lower().strip()
        if not any(filter_string in link for filter_string in filter_list):
            filtered_entries.append(entry)
    return filtered_entries


#standardize the order all the columns are in. Pass this in process function later 
# Define the desired column order

def reorder_dataframe_columns(df: pd.DataFrame) -> pd.DataFrame:
    """
    Reorders the columns of the DataFrame to match the desired order.
    Any missing columns will be added with default empty values.
    
    Args:
        df (pd.DataFrame): The input DataFrame.
        
    Returns:
        pd.DataFrame: The reordered DataFrame.
    """
    DESIRED_COLUMN_ORDER = [
    "id", "name", "published", "outlet", "title", "authors",
    "category", "market", "categoryorder", "articleorder",
    "url", "description", "text", "image",
    "error", "sentiment", "firstEyes"
    ]
    # Add any missing columns with default empty values
    for column in DESIRED_COLUMN_ORDER:
        if column not in df.columns:
            df[column] = ""
    # Reorder the columns
    df = df[DESIRED_COLUMN_ORDER]
    # Replace all NaN values with empty strings
    df = df.fillna("")
    return df

#use this one when you're passing multiple searches at once 
#have set this up as a DF so you can also pass info on what the search that generated the data was 
# def get_multi_feed(df):
#     entries = []
#     global rss_bytes_scraped

#     for index, row in df.iterrows():
#         rss_url = row["url"]
#         feed_id = row.get("id", "")
#         feed_name = row.get("name","")

#         feed = feedparser.parse(rss_url)

#         for entry in feed.entries:
#             link = entry.link
            
#             # Clean the link
#             if "&url=" in link:
#                 link = link.split("&url=")[-1]
#             if "&ct=" in link:
#                 link = link.split("&ct=")[0]

#             # Create a processed entry with additional id and name fields
#             processed_entry = {
#                 "id": feed_id,
#                 "name": feed_name,
#                 "title": clean_and_convert_to_utf8(entry.title) if "title" in entry else "",
#                 "link": link,
#                 "date": entry.date if "date" in entry else "",
#                 "summary": clean_and_convert_to_utf8(entry.summary) if "summary" in entry else "",
#             }
#             entries.append(processed_entry)
#     return entries

#new version of get_multi to better handle cleanign the URLs 
def get_multi_feed(df):
    entries = []
    global rss_bytes_scraped

    for index, row in df.iterrows():
        rss_url = row["url"]
        feed_id = row.get("id", "")
        feed_name = row.get("name", "")

        feed_entries = fetch_feed_entries(rss_url)

        for entry in feed_entries:
            raw_link = entry.get("link", "")
            link = clean_google_news_url(raw_link)

            processed_entry = {
                "id": feed_id,
                "name": feed_name,
                "title": clean_and_convert_to_utf8(entry["title"]) if "title" in entry else "",
                "link": link,
                "date": entry.get("date", ""),
                "summary": clean_and_convert_to_utf8(entry["summary"]) if "summary" in entry else "",
                "outlet": (entry.get("source") or {}).get("title", ""),
            }
            entries.append(processed_entry)

    return entries

#function to do the initial cleanup of the RSS data. This is the baseline status for each clipset. 
# def get_single_feed(i):
#     feed = feedparser.parse(i)
#     entries = []
#     for entry in feed.entries:
#         entries.append({
#             "title": entry.title,
#             "link": entry.link,
#             "date": entry.date,
#             "summary": entry.summary,
#         })

#     for item in entries:
#         if "link" in item and "&url=" in item['link']:
#             item["link"] = item["link"].split("&url=")[-1]

#     for item in entries:
#         if "link" in item and "&ct=" in item['link']:      
#             item["link"] = item["link"].split("&ct=")[0]

#     for item in entries: 
#         if "title" in item:
#             item['title'] = clean_and_convert_to_utf8(item["title"])

#     for item in entries: 
#         if "summary" in item:
#             item['summary'] = clean_and_convert_to_utf8(item["summary"])
#     return(entries)

#updated single feed to better handle URLs 
def get_single_feed(i):
    feed_entries = fetch_feed_entries(i)
    entries = []

    for entry in feed_entries:
        raw_link = entry.get("link", "")
        cleaned_link = clean_google_news_url(raw_link)

        entries.append({
            "title": clean_and_convert_to_utf8(entry["title"]) if "title" in entry else "",
            "link": cleaned_link,
            "date": entry.get("date", ""),
            "summary": clean_and_convert_to_utf8(entry["summary"]) if "summary" in entry else "",
        })

    return entries

#get the link preview, and if not available, just use the original content from the RSS entry. 
#this might be made moot if you just skip ahead to a newsPaper pull 
def get_link_preview(i):
    if passive_row(i) or restricted_url(i.get('link', '')):
        return local_article(i)
    url = i['link']
    feed_id = i.get("id", "")
    feed_name = i.get("name","")
    """Fetches and extracts metadata for a link preview."""
    mobile_user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.5735.199 Safari/537.36"
    headers = {
        "User-Agent": mobile_user_agent,
    }
    try:
        response = guarded_get(url, headers=headers, timeout=15)
        response.raise_for_status()  # Raise HTTPError for bad responses (4xx or 5xx)
        soup = BeautifulSoup(response.content, "html.parser")
        title = soup.find("meta", property="og:title") or soup.find("title")
        description = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "description"})
        image = soup.find("meta", property="og:image")
        siteName = soup.find("meta", property="og:site_name")
        return {
            "id": feed_id,
            "name": feed_name,
            "published": i['date'],
            "outlet": siteName["content"] if siteName else urlparse(url).netloc,
            "title": title["content"] if title else i['title'], # If title not found, use domain.
            "description": description["content"] if description else i['summary'],
            "image": image["content"] if image else "",
            "url": url,
            "firstEyes": timestamp
        }
    except requests.exceptions.RequestException as e:
        print(f"Error fetching URL: {e}")
        return {
            "id": feed_id,
            "name": feed_name,
            "published": i['date'],
            "outlet": urlparse(url).netloc,
            "title": i['title'], # If title not found, use domain.
            "description": i['summary'],
            "image": "",
            "url": url,
            "firstEyes": timestamp
        }
    except Exception as general_exception:
        print(f"General Error: {general_exception}")
        return {
            "id": feed_id,
            "name": feed_name,
            "published": i['date'],
            "outlet": urlparse(url).netloc,
            "title": i['title'], # If title not found, use domain.
            "description": i['summary'],
            "image": "",
            "url": url,
            "firstEyes": timestamp
        }

#simple function to make sure each DF has the core columns
def insert_columns(df):
    """
    Inserts specified columns into a DataFrame between 'description' and 'image'.

    Args:
        df (pd.DataFrame): The DataFrame to modify.

    Returns:
        pd.DataFrame: The modified DataFrame.
    """
    required_columns = ["category", "market", "categoryorder", "articleorder", "authors", "sentiment"]
    insert_after = "description"
    if insert_after not in df.columns:
        raise ValueError(f"Column '{insert_after}' not found in DataFrame.")
    insert_index = df.columns.get_loc(insert_after) + 1 #Find the index after the insert_after column.
    for col in reversed(required_columns): #insert in reverse order to preserve the list order.
        if col not in df.columns:
            df.insert(insert_index, col, None)
    return df

#this combines the new data with the master data set and saves. 
#sets default days to 3 
def process_csv(filepath, new_data, savepath, appfile, dayNumber=3, *, raise_errors=False, replace_urls=False):
    """
    Updates the full archive and writes both exports for the last dayNumber days.
    """
    try:
        file_exists = os.path.exists(filepath)
        # Start a new archive or load the existing one, then use the same export path.
        df = pd.read_csv(filepath) if file_exists else pd.DataFrame()
        # Append new data
        new_df = pd.DataFrame(new_data)
        if 'firstEyes' in new_df.columns:
            new_df['firstEyes'] = pd.to_datetime(new_df['firstEyes'], errors='coerce')
            if 'published' in new_df.columns:
                new_df['published'] = pd.to_datetime(new_df['published'], errors='coerce', utc=True)
        if replace_urls and not new_df.empty:
            # A recovered article may already have been exported as a fallback.
            # Keep its original observation time when replacing it with finished work.
            if not df.empty:
                first_seen = dict(zip(df['url'], pd.to_datetime(df['firstEyes'], errors='coerce')))
                for index, row in new_df.iterrows():
                    if row['url'] in first_seen:
                        new_df.at[index, 'firstEyes'] = first_seen[row['url']]
                df = df[~df['url'].isin(new_df['url'])]
        df = new_df.copy() if df.empty else pd.concat([df, new_df], ignore_index=True)
        if 'firstEyes' in df.columns:
            df['firstEyes'] = pd.to_datetime(df['firstEyes'], errors='coerce')
            if 'published' in df.columns:
                df['published'] = pd.to_datetime(df['published'], errors='coerce', utc=True)
        # Remove duplicates
        df = df.sort_values('firstEyes').drop_duplicates(subset='url', keep='first')
        df = df.sort_values(by="published", ascending=False).reset_index(drop=True)
        #make sure it has all the columns you need 
        df = insert_columns(df)
        #reorder all those columns 
        df = reorder_dataframe_columns(df)
        # Save the updated full data
        write_csv_atomic(df, filepath)
        if not file_exists:
            print(f"CSV file created at: {filepath}")
        # filtering to show only the last n days, 3 is default
        daysFilter = datetime.now(timezone.utc) - timedelta(days=dayNumber)
        dfWeek = df[df['published'] >= daysFilter]
        write_csv_atomic(dfWeek, savepath)
        write_csv_atomic(dfWeek, appfile)
    except Exception as e:
        print(f"Error processing CSV file: {e}")
        if raise_errors:
            raise
