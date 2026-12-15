#just a quick script to check out accessing og meta data 
#py ./scripts/saf.py

import getFunc as gf 
import newsFunc as nf

SearchName = "saf"
script_to_run = "./development/single.py"  # Replace with the actual path
filepath = "./masterdata/saf.csv"
appfile = './uploads/saf.csv'
tsPath = "./timestamps/safTS.json"
rss_url = "https://www.google.com/alerts/feeds/07456959579114045064/2491764233870694170" #SAF
savepath = "./data/saf.csv"

now = gf.datetime.now()
timestamp = now.isoformat()
entries = gf.get_single_feed(rss_url)

#this is where you should dedupe, to minimize the URL calls
entries = gf.filter_entries_by_link(entries)
entries = gf.deduplicate_list_with_dataframe(entries, filepath, url_key='link', link_column='url')

if len(entries) == 0:
    tsUse = {"timestamp": timestamp, "entries": 0} #create timestamp to mark when an item was first observed 
    print("No new content. Exiting script.") #do you need to insert something here to strip off things older than 7 days? 
    gf.append_to_json_file(tsPath, tsUse)
    gf.sys.exit()

#this is where you should get full text and apply any AI functions. This way it's all only being applied to new/unique things and not the whole dataset 

tsUse = {"timestamp": timestamp, "entries": len(entries)} #create timestamp to mark when an item was first observed 
# outPut = [gf.get_link_preview(value) for value in gf.tqdm(entries)]
outPut = nf.process_articles(entries)
dfNew = gf.pd.DataFrame(outPut)
gf.process_csv(filepath, dfNew, savepath, appfile)
gf.append_to_json_file(tsPath, tsUse)
nf.save_scraped_data(timestamp, SearchName)
print("Added " , len(entries), " new entries")

print(f"\n{'~' * 99}\n")
print(" END SAF SCRIPT")
print(f"\n{'~' * 99}\n")