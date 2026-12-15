#just a quick script to check out accessing og meta data
#py ./scripts/kidango.py

import getFunc as gf 
import aiFunc as ai 
import newsFunc as nf

SearchName = "kidango"
filepath = "./masterdata/kidango.csv"
appfile = "./uploads/kidango.csv"
tsPath = "./timestamps/kidango.json"
savepath = "./data/kidango.csv"
noInterest = "./masterdata/kidangoNo.csv"
rss_url = "./static/kidango.csv" 

now = gf.datetime.now()
timestamp = now.isoformat()

df = gf.pd.read_csv(rss_url)
entries = gf.get_multi_feed(df)

print("Entries = " , len(entries))
#filtering out by blacklisted domains. Blacklist is in the function.
entries = gf.filter_entries_by_link(entries)
#this is where you should dedupe, to minimize the URL calls
entries = gf.deduplicate_list_with_dataframe(entries, filepath, url_key='link', link_column='url')
# #second dedupe to remove stories the AI has already decided it's not interested in
# entries = gf.deduplicate_list_with_dataframe(entries, noInterest, url_key='link', link_column='link')
print("New Entries = " , len(entries))

#this is where you should get full text and apply any AI functions. This way it's all only being applied to new/unique things and not the whole dataset 

#if entries has nothing in it, kill the script. 
if len(entries) == 0:
    tsUse = {"timestamp": timestamp, "entries": 0} #create timestamp to mark when an item was first observed 
    print("No new content. Exiting script.") #do you need to insert something here to strip off things older than 7 days? 
    gf.append_to_json_file(tsPath, tsUse)
    gf.sys.exit()

# print("Running AI Filter")
# #this is where you should get full text and apply any AI functions. This way it's all only being applied to new/unique things and not the whole dataset 
# entries = ai.cef_interest_filter(entries)
# print("AI Filter Finished")
# print(len(entries), " entries remaining")

tsUse = {"timestamp": timestamp, "entries": len(entries)} #create timestamp to mark when an item was first observed 
outPut = [gf.get_link_preview(value) for value in gf.tqdm(entries)]
dfNew = gf.pd.DataFrame(outPut)
gf.process_csv(filepath, dfNew, savepath, appfile)
gf.append_to_json_file(tsPath, tsUse)
# nf.save_scraped_data(timestamp, SearchName)
print("Added " , len(entries), " new entries")