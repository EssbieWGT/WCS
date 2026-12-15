# script to go download the latest clips from the website and store them

import pandas as pd
import os
from datetime import datetime
import requests
from io import StringIO

#URL list 

df = pd.read_csv("./harvested/targets.csv") 

def update_csv_from_url(df):
    """
    Iterates over a DataFrame, checks if a CSV at filePath exists,
    appends it with new data from a CSV at url, combines and then deduplicates.
    If file is not found, saves url_data to filePath.
    Args:
        df (pd.DataFrame): DataFrame with 'url' and 'filePath' columns.
    """
    for index, row in df.iterrows():
        url = row['url']
        file_path = row['filePath']

        try:
            # Fetch data from URL
            response = requests.get(url)
            response.raise_for_status()
            url_data = pd.read_csv(StringIO(response.text))

            # Add current date
            url_data['date_updated'] = datetime.now().strftime('%Y-%m-%d')
            url_data = url_data.drop_duplicates(subset=['url'])

            if os.path.exists(file_path):
                # Load existing CSV
                existing_data = pd.read_csv(file_path)

                # Combine the dataframes
                combined_data = pd.concat([existing_data, url_data], ignore_index=True)

                # Deduplicate based on 'url' column after combining
                combined_data = combined_data.drop_duplicates(subset=['url'], keep="first")

                # Save the updated CSV
                combined_data.to_csv(file_path, index=False)
            else:
                # Save url_data to the file_path
                url_data.to_csv(file_path, index=False)
                print(f"File created at {file_path} from URL data.")

        except requests.exceptions.RequestException as e:
            print(f"Error fetching data from {url}: {e}")
        except pd.errors.EmptyDataError:
            print(f"No data found at {url}")
        except Exception as e:
            print(f"An unexpected error occurred processing {url}: {e}")

update_csv_from_url(df)