#py ./scripts/gitPush.py

import subprocess
import os 
import sys
from datetime import datetime, timedelta, timezone
import getFunc as gf 

message = "Automated Push"
repo_path = "C:\\Users\\wesle\\Desktop\\Coding Projects\\wcs"

def git_push(message):

    try:
        branch = subprocess.check_output(['git', 'branch', '--show-current'], text=True, timeout=10).strip()
        if branch != 'main':
            print(f'Publication skipped on development branch {branch}; local collection remains available.')
            return
        gf.append_to_json_file("./uploads/allts.json", gf.datetime.now().isoformat())
        subprocess.run(["git", "add",  "."], check=True, timeout=30)
        subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "check_secrets.py")], check=True, timeout=30)
        subprocess.run(["git", "commit", "-m", message], check=True, timeout=30)
        subprocess.run(["git", "push", "origin", "main"], check=True, timeout=60) # or "master"
        print("Git push successful!")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        print(f"Git push failed: {e}")
        raise

if __name__ == "__main__":
    git_push("Message")
