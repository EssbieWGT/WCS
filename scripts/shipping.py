#just a quick script to check out accessing og meta data
#py ./scripts/shipping.py

import getFunc as gf 
import aiFunc as ai 
import newsFunc as nf

SearchName = "shipping"
filepath = "./masterdata/shipping.csv"
appfile = "./uploads/shipping.csv"
tsPath = "./timestamps/shipping.json"
savepath = "./data/shipping.csv"
noInterest = "./masterdata/shippingNo.csv"
rss_url = "./static/shipping.csv" #List of Shipping Searches

now = gf.datetime.now()
timestamp = now.isoformat()

df = gf.pd.read_csv(rss_url, encoding="cp1252", encoding_errors="replace")
entries = gf.get_multi_feed(df)

print("New Entries = " , len(entries))
#filtering out by blacklisted domains. Blacklist is in the function.
entries = gf.filter_entries_by_link(entries)
#this is where you should dedupe, to minimize the URL calls
entries = gf.deduplicate_list_with_dataframe(entries, filepath, url_key='link', link_column='url')
#second dedupe to remove stories the AI has already decided it's not interested in
entries = gf.deduplicate_list_with_dataframe(entries, noInterest, url_key='link', link_column='link')
print("DeDuped Entries = " , len(entries))

#if entries has nothing in it, kill the script. 
if len(entries) == 0:
    tsUse = {"timestamp": timestamp, "entries": 0} #create timestamp to mark when an item was first observed 
    print("No new content. Exiting script.") #do you need to insert something here to strip off things older than 7 days? 
    gf.append_to_json_file(tsPath, tsUse)
    gf.sys.exit()

print("Running AI Filter")
#this is where you should get full text and apply any AI functions. This way it's all only being applied to new/unique things and not the whole dataset 
entries = ai.shipping_interest_filter(entries)
print("AI Filter Finished")

tsUse = {"timestamp": timestamp, "entries": len(entries)} #create timestamp to mark when an item was first observed 
print("Getting Full Text")
outPut = nf.process_articles(entries) #this way gets the full text
# outPut = [gf.get_link_preview(value) for value in gf.tqdm(entries)] #this is where you should get full text 
print("Got Full Text")
#this is where you should have AI summarize the full text
dfNew = gf.pd.DataFrame(outPut)
gf.process_csv(filepath, dfNew, savepath, appfile)
gf.append_to_json_file(tsPath, tsUse)
nf.save_scraped_data(timestamp, SearchName)
print("Added " , len(entries), " new entries")

print(f"\n{'~' * 99}\n")
print(" END SHIPPING SCRIPT")
print(f"\n{'~' * 99}\n")