#py ./scripts/gitPush.py

import subprocess
import os 
from datetime import datetime, timedelta, timezone
import getFunc as gf 

message = "Automated Push"
repo_path = "C:\\Users\\wesle\\Desktop\\Coding Projects\\wcs"

now = gf.datetime.now()
timestamp = now.isoformat()
gf.append_to_json_file("./uploads/allts.json", timestamp)

def git_push(message):

    try:
        subprocess.run(["git", "add",  "."], check=True, timeout=30)
        subprocess.run(["git", "commit", "-m", message], check=True, timeout=30)
        subprocess.run(["git", "push", "origin", "main"], check=True, timeout=60) # or "master"
        print("Git push successful!")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        print(f"Git push failed: {e}")
        raise

if __name__ == "__main__":
    git_push("Message")
