#just a quick script to check out accessing og meta data 
#py ./scripts/nhfa.py

import getFunc as gf 
import newsFunc as nf

#define values 
SearchName = "nhfa"
appfile = "./uploads/nhfa.csv"
filepath = "./masterdata/nhfa.csv"
tsPath = "./timestamps/nhfa.json"
savepath = "./data/nhfa.csv"
rss_url = "https://www.google.com/alerts/feeds/07456959579114045064/16174808522095472731" #NHFA

now = gf.datetime.now()
timestamp = now.isoformat()
entries = gf.get_single_feed(rss_url)


#filtering out by blacklisted domains. Blacklist is in the function.
entries = gf.filter_entries_by_link(entries)
#this is where you should dedupe, to minimize the URL calls
entries = gf.deduplicate_list_with_dataframe(entries, filepath, url_key='link', link_column='url')

#this is where you should get full text and apply any AI functions. This way it's all only being applied to new/unique things and not the whole dataset 


#if entries has nothing in it, kill the script. 
if len(entries) == 0:
    tsUse = {"timestamp": timestamp, "entries": 0} #create timestamp to mark when an item was first observed 
    print("No new content. Exiting script.") #do you need to insert something here to strip off things older than 7 days? 
    gf.append_to_json_file(tsPath, tsUse)
    gf.sys.exit()

tsUse = {"timestamp": timestamp, "entries": len(entries)} #create timestamp to mark when an item was first observed 
outPut = [gf.get_link_preview(value) for value in gf.tqdm(entries)]
dfNew = gf.pd.DataFrame(outPut)
gf.process_csv(filepath, dfNew, savepath, appfile)
gf.append_to_json_file(tsPath, tsUse)
nf.save_scraped_data(timestamp, SearchName)
print("Added " , len(entries), " new entries")