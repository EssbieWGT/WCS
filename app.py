from flask import Flask, render_template, request, redirect, url_for, session, send_from_directory, Response
from flask import flash
import os
import csv
import io
from werkzeug.utils import secure_filename
from datetime import datetime
import pandas as pd
import re
import json
import secrets
import sys
from pathlib import Path
import chardet
from dotenv import load_dotenv  # Load environment variables from .env file


app = Flask(__name__)
TEMP_UPLOAD_FOLDER = os.getenv('WCS_UPLOAD_FOLDER', 'uploads')
os.makedirs(TEMP_UPLOAD_FOLDER, exist_ok=True)
app.config['TEMP_UPLOAD_FOLDER'] = TEMP_UPLOAD_FOLDER


@app.context_processor
def tricare_preview_flag():
    return {'tricare_story_preview_enabled': os.getenv('WCS_TRICARE_STORIES', '1') == '1',
            'grouped_report':None,'clip_rows':None,'interactive':False,'standalone':False,'csrf_token':'','preview_data':{}}

PERSISTENT_UPLOAD_FOLDER = os.getenv('WCS_PERSISTENT_UPLOAD_FOLDER', "/var/uploads")
os.makedirs(PERSISTENT_UPLOAD_FOLDER, exist_ok=True)
app.config['PERSISTENT_UPLOAD_FOLDER'] = PERSISTENT_UPLOAD_FOLDER

# Hardcoded login credentials
app.secret_key = os.getenv('FLASK_SECRET_KEY')
USERNAME = os.getenv('LOGIN_USERNAME')
PASSWORD = os.getenv('LOGIN_PASSWORD')

# Simple in-memory tracking
usage_tracking = {"live_view": 0, "view": 0}

# Helper function to list files from temporary storage (for main page)
def get_temp_files():
    """Fetches CSV files from temporary storage for main page."""
    if not os.path.exists(TEMP_UPLOAD_FOLDER):
        return []
    files = [f for f in os.listdir(TEMP_UPLOAD_FOLDER) if f.endswith(".csv") and not f.endswith("view.csv")]
    files.sort(key=lambda f: f.lower())  # Sorts case-insensitively
    return files

# Helper function to list files from persistent storage (for view.html)
def get_persistent_files():
    """Fetches user-uploaded CSV files from persistent storage."""
    if not os.path.exists(PERSISTENT_UPLOAD_FOLDER):
        return []
    files = [f for f in os.listdir(PERSISTENT_UPLOAD_FOLDER) if f.endswith(".csv")]
    files.sort(key=lambda f: f.lower())  # Sort case-insensitively
    return files

# Helper function to get CSV files
def get_csv_files():
    # Fetch only CSV files and exclude 'view' files, then sort alphabetically
    files = [f for f in os.listdir(TEMP_UPLOAD_FOLDER) if f.endswith(".csv") and not f.endswith("view.csv")]
    files.sort(key=lambda f: f.lower())  # Sorts case-insensitively
    return files

@app.route('/', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        if request.form['username'] == USERNAME and request.form['password'] == PASSWORD:
            session['logged_in'] = True
            return redirect(url_for('main_page'))
        return "Invalid credentials, try again."
    return render_template('login.html')

@app.route('/main')
def main_page():
    if not session.get('logged_in'):
        return redirect(url_for('login'))
    files = get_csv_files()
    return render_template('main.html', files=files, navigation=True)

@app.route('/download/<filename>')
def download_file(filename):
    if filename.lower() == 'tricare.csv':
        response = tricare_display_csv(attachment=True)
        if response is not None:
            return response
    return send_from_directory(app.config['TEMP_UPLOAD_FOLDER'], filename, as_attachment=True)

@app.route('/upload/<filename>', methods=['POST'])
def upload_file(filename):
    if 'file' not in request.files:
        flash("No file uploaded", "error")
        return redirect(url_for('main_page'))

    file = request.files['file']
    if file.filename == '':
        flash("No selected file", "error")
        return redirect(url_for('main_page'))

    original_filename = secure_filename(filename)
    new_filename = f"{os.path.splitext(original_filename)[0]}view.csv"

    persistent_file_path = os.path.join(app.config['PERSISTENT_UPLOAD_FOLDER'], new_filename)
    temp_file_path = os.path.join(app.config['TEMP_UPLOAD_FOLDER'], new_filename)

    try:
        # Save file to persistent storage
        file.save(persistent_file_path)
        file.stream.seek(0)  # Reset stream position
        # Save file to temporary storage
        file.save(temp_file_path)

        if file.filename.lower().endswith('.xlsx'):
            excel_data = pd.read_excel(persistent_file_path, engine='openpyxl')
            excel_data.to_csv(persistent_file_path, index=False, encoding='utf-8-sig')
            excel_data.to_csv(temp_file_path, index=False, encoding='utf-8-sig')
        else:
            # Detect encoding of the uploaded CSV
            with open(persistent_file_path, 'rb') as f:
                detected_encoding = chardet.detect(f.read())['encoding']

            # Read CSV data
            csv_data = pd.read_csv(persistent_file_path, encoding=detected_encoding, dtype=str, keep_default_na=False)

            # Define text normalization
            def normalize_text(text):
                if isinstance(text, str):
                    text = text.replace('', "'").replace('“', '"').replace('”', '"')
                    text = text.replace('‘', "'").replace('’', "'").replace('–', '-')
                    text = re.sub(r'[^\x00-\x7F]+', '', text)
                return text

            # Normalize CSV data
            csv_data = csv_data.applymap(normalize_text)

            # Save normalized CSV data
            csv_data.to_csv(persistent_file_path, index=False, encoding='utf-8-sig')
            csv_data.to_csv(temp_file_path, index=False, encoding='utf-8-sig')

        # Record upload timestamp
        timestamp_path = os.path.join(app.config['TEMP_UPLOAD_FOLDER'], 'upload_timestamp.txt')
        with open(timestamp_path, 'w', encoding='utf-8') as f:
            f.write(datetime.now().strftime('%Y-%m-%d %H:%M:%S'))

        flash(f"File '{original_filename}' uploaded and processed successfully!", "success")

    except Exception as e:
        flash(f"Error processing file: {e}", "error")

    return redirect(url_for('main_page'))

@app.route('/uploads/<filename>')
def uploads(filename):
    if filename.lower() == 'tricare.csv':
        response = tricare_display_csv()
        if response is not None:
            return response
    # Editorial selections survive deployments in persistent storage.
    if filename.lower().endswith('view.csv') and os.path.isfile(os.path.join(app.config['PERSISTENT_UPLOAD_FOLDER'], filename)):
        return send_from_directory(app.config['PERSISTENT_UPLOAD_FOLDER'], filename)
    return send_from_directory(app.config['TEMP_UPLOAD_FOLDER'], filename)


@app.route('/tricare/stories')
def tricare_stories():
    if not session.get('logged_in'):
        return redirect(url_for('login'))
    if os.getenv('WCS_TRICARE_STORIES', '1') != '1':
        return 'TRICARE story preview is disabled', 404
    path = os.path.join(app.config['TEMP_UPLOAD_FOLDER'], 'tricare.stories.json')
    try:
        with open(path, encoding='utf-8') as stream:
            report = json.load(stream)
    except FileNotFoundError:
        return 'Run the development evaluation or opt-in collector to generate stories.', 404
    return render_template('tricare_stories.html', report=report, navigation=True)

@app.route('/live_view/<filename>')
def live_view(filename):
    usage_tracking["live_view"] += 1
    report = load_tricare_groups() if filename.lower()=='tricare.csv' else None
    if report and session.get('logged_in'):
        session.setdefault('tricare_csrf', secrets.token_urlsafe(32))
    return render_template('live_view.html', filename=filename, navigation=True,
                           grouped_report=report, csrf_token=session.get('tricare_csrf',''))


def load_tricare_groups():
    if os.getenv('WCS_TRICARE_STORIES', '1') != '1':
        return None
    path=Path(app.config['TEMP_UPLOAD_FOLDER'])/'tricare.stories.json'
    if not path.exists():
        return None
    script_path=str(Path(__file__).resolve().parent/'scripts')
    if script_path not in sys.path:
        sys.path.insert(0,script_path)
    from tricare_presentation import present
    report=json.loads(path.read_text(encoding='utf-8'))
    override_path=Path(app.config['PERSISTENT_UPLOAD_FOLDER'])/'tricare.representatives.json'
    overrides=json.loads(override_path.read_text(encoding='utf-8')) if override_path.exists() else {}
    return present(report,previous=report,overrides=overrides)


def tricare_display_csv(attachment=False):
    """Export precisely the representatives and scores used by the Live view."""
    report = load_tricare_groups()
    if report is None:
        return None
    columns = ['id','name','published','outlet','title','authors','category','market',
               'categoryorder','articleorder','url','description','text','image',
               'error','sentiment','firstEyes']
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output,fieldnames=columns,extrasaction='ignore')
    writer.writeheader()
    for group in report['clusters']:
        row = dict(report['records'][group['representative']])
        row.update(published=group.get('first_published') or row.get('published',''),
                   sentiment=group['display_sentiment'],
                   outlet=row.get('normalized_outlet') or row.get('outlet',''),
                   url=group['preferred_editorial_url'])
        writer.writerow(row)
    response = Response('\ufeff'+output.getvalue(),mimetype='text/csv')
    response.headers['Content-Disposition'] = ('attachment' if attachment else 'inline')+'; filename="tricare.csv"'
    return response


@app.route('/tricare/representative',methods=['POST'])
def choose_tricare_representative():
    if not session.get('logged_in'):
        return 'Sign in to save representative preferences',401
    if not session.get('tricare_csrf') or not secrets.compare_digest(request.headers.get('X-CSRF-Token',''),session['tricare_csrf']):
        return 'Reload this page before saving',403
    report=load_tricare_groups()
    if report is None:
        return 'Grouped display disabled',404
    data=request.get_json(silent=True) or {}
    if not isinstance(data,dict):
        return 'Expected a representative selection object',400
    group=next((g for g in report['clusters'] if g['story_id']==data.get('story_id')),None)
    if not group or data.get('representative') not in [c['key'] for c in group['children']]:
        return 'Representative must belong to this story',400
    from update_queue import update_lock
    from safe_files import atomic_text_file
    path=Path(app.config['PERSISTENT_UPLOAD_FOLDER'])/'tricare.representatives.json'
    with update_lock(path.with_suffix('.lock')):
        choices=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        choices[group['story_id']]=data['representative']
        with atomic_text_file(path) as stream:
            json.dump(choices,stream)
    return {'saved':True}

@app.route('/state_summary/<filename>')
def state_summary(filename):
    return render_template('state_summary.html', filename=filename, navigation=True)

@app.route('/view/<filename>/<option>')
def view_file(filename, option):
    usage_tracking["view"] += 1
    lower_filename = filename.lower()
    if lower_filename == 'joly.csv':
        return render_template('jolyview.html', filename=filename, navigation=True)
    lower_option = option.lower()
    if lower_filename == 'tricare.csv' and lower_option in ('links','cards'):
        report=load_tricare_groups()
        if report:
            selected_path=Path(app.config['PERSISTENT_UPLOAD_FOLDER'])/'tricareview.csv'
            if not selected_path.exists():
                selected_path=Path(app.config['TEMP_UPLOAD_FOLDER'])/'tricareview.csv'
            if selected_path.exists():
                with selected_path.open(encoding='utf-8-sig',newline='') as stream:
                    selected={r.get('url'):r for r in csv.DictReader(stream)}
                groups=[]
                for group in report['clusters']:
                    choices=[selected[report['records'][i].get('url')] for i in group['members'] if report['records'][i].get('url') in selected]
                    if choices:
                        def order(value):
                            try:
                                return float(value or 0)
                            except (TypeError,ValueError):
                                return 0
                        editorial=min(choices,key=lambda r:(order(r.get('categoryorder')),order(r.get('articleorder'))))
                        group.update(category=editorial.get('category',''),categoryorder=order(editorial.get('categoryorder')),articleorder=order(editorial.get('articleorder')))
                        groups.append(group)
                report['clusters']=sorted(groups,key=lambda g:(g['categoryorder'],g['articleorder']))
                clip_rows=[]
                categories={}
                for group in report['clusters']:
                    row={key: report['records'][group['representative']].get(key, '') for key in ('title','outlet','published','authors','market','description','domain','state')}
                    row['outlet']=report['records'][group['representative']].get('normalized_outlet') or row['outlet']
                    categories.setdefault(group['category'], len(categories)+1)
                    row.update(category=group['category'], categoryorder=categories[group['category']], articleorder=group['articleorder'], url=group['preferred_editorial_url'])
                    clip_rows.append(row)
                return render_template(lower_option+'.html',filename=filename,navigation=True,clip_rows=clip_rows)
    if lower_option == 'links':
        return render_template('links.html', filename=filename, navigation=True)
    elif lower_option == 'cards':
        return render_template('cards.html', filename=filename, navigation=True)
    return render_template('view.html', filename=filename)
def view_file(filename):
    usage_tracking["view"] += 1
    return render_template('view.html', filename=filename, navigation=True)

#to create a way to access the stored files
@app.route('/files/<path:filename>')
def serve_file(filename):
    return send_from_directory(app.config['PERSISTENT_UPLOAD_FOLDER'], filename)

@app.route('/logout')
def logout():
    session.pop('logged_in', None)
    return redirect(url_for('login'))

# Debug Route (Check storage locations)
@app.route('/debug')
def debug_storage():
    """Debugging page to check files in both storage locations."""
    temp_files = get_temp_files()
    persistent_files = get_persistent_files()
    appMap = app.url_map
    return f"""
    <h3>Temporary Storage Files:</h3> {temp_files}
    <h3>Persistent Storage Files:</h3> {persistent_files}
    <h3>App Director: </h3> {appMap}
    """
if __name__ == '__main__':
    app.run(debug=True)
