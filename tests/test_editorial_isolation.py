"""Exercise the existing upload/selection/render routes with private trial files."""
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

class EditorialIsolationTests(unittest.TestCase):
    def test_existing_selection_upload_and_report_routes_use_trial_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            uploads = root / 'uploads'
            persistent = root / 'selected'
            with patch.dict(os.environ, WCS_UPLOAD_FOLDER=str(uploads),
                            WCS_PERSISTENT_UPLOAD_FOLDER=str(persistent)):
                spec = importlib.util.spec_from_file_location('wcs_trial_app', Path(__file__).resolve().parents[1] / 'app.py')
                module = importlib.util.module_from_spec(spec)
                with patch.dict(sys.modules, wcs_trial_app=module):
                    spec.loader.exec_module(module)
            module.app.config.update(TESTING=True, SECRET_KEY='private-test-session')
            csv = b'category,categoryorder,articleorder,title,outlet,url,description,published,sentiment\nNews,1,1,DHA care access,Test outlet,https://example.com/story,Military health coverage,2026-12-15T09:00:00-05:00,0\n'
            (uploads / 'tricare.csv').write_bytes(csv)
            client = module.app.test_client()
            with client.session_transaction() as session:
                session['logged_in'] = True
            self.assertEqual(client.get('/main').status_code, 200)
            with client.get('/uploads/tricare.csv') as response:
                self.assertEqual(response.data, csv)
            self.assertEqual(client.get('/live_view/tricare.csv').status_code, 200)
            (uploads / 'tricareview.csv').write_bytes(b'older packaged selection')
            (persistent / 'tricareview.csv').write_bytes(b'newer live selection')
            with client.get('/uploads/tricareview.csv') as response:
                self.assertEqual(response.data, b'newer live selection')
            # Collected raw data continues to come from the current collection export.
            (persistent / 'tricare.csv').write_bytes(b'unrelated persistent raw file')
            with client.get('/uploads/tricare.csv') as response:
                self.assertEqual(response.data, csv)
            response = client.post('/upload/tricare.csv', data={
                'file': (io.BytesIO(csv), 'selected.csv')}, content_type='multipart/form-data')
            self.assertEqual(response.status_code, 302)
            self.assertTrue((uploads / 'tricareview.csv').exists())
            self.assertTrue((persistent / 'tricareview.csv').exists())
            with client.get('/files/tricareview.csv') as response:
                self.assertIn(b'DHA care access', response.data)
            self.assertIn(b'tricareview.csv', client.get('/view/tricare.csv/links').data)
            self.assertEqual(client.get('/view/tricare.csv/cards').status_code, 200)

if __name__ == '__main__':
    unittest.main()
