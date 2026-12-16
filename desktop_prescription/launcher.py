import ctypes
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
from secrets import token_urlsafe
import sys
from tempfile import TemporaryDirectory
import time
import webbrowser
from urllib.parse import parse_qs, quote, urlsplit


HERE = Path(__file__).resolve().parent
ASSETS = HERE / 'www'
MAX_TEMPLATE_SIZE = 5 * 1024 * 1024
FILES = {
    'designer.html', 'designer.js', 'sample.json', 'stimulsoft.reports.pack.js',
    'stimulsoft.viewer.pack.js', 'stimulsoft.designer.pack.js', 'stimulsoft.blockly.editor.pack.js',
}


def project_root():
    configured = os.environ.get('EMEDIX_PROJECT_ROOT')
    if configured:
        return Path(configured).resolve(strict=True)
    executable_folder = Path(sys.executable).parent if getattr(sys, 'frozen', False) else HERE.parents[1]
    for directory in (executable_folder, Path(r'C:\e-medic')):
        if (directory / 'medics_backend').is_dir() or (directory / 'Protos').is_dir():
            return directory
    raise FileNotFoundError('Place the designer in the E-Medic folder or set EMEDIX_PROJECT_ROOT.')


class DatabaseRequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def local_api(endpoint, book_code=None):
    try:
        port = int(os.environ.get('EMEDIX_DESIGNER_API_PORT', '8000'))
        headers = {'X-Book-Code': book_code} if book_code else {}
        with closing(HTTPConnection('127.0.0.1', port, timeout=8)) as connection:
            connection.request('GET', endpoint, headers=headers)
            response = connection.getresponse()
            content = response.read(MAX_TEMPLATE_SIZE + 1)
        if len(content) > MAX_TEMPLATE_SIZE:
            raise DatabaseRequestError(502, 'The local API returned too much data.')
        result = json.loads(content)
    except (OSError, ValueError, HTTPException) as error:
        raise DatabaseRequestError(503, 'Start the local E-Medic backend to load saved prescriptions.') from error
    if response.status != 200:
        detail = result.get('detail') if isinstance(result, dict) else None
        raise DatabaseRequestError(response.status, detail if isinstance(detail, str) else 'Could not load the saved prescription.')
    return result


def database_data(resource, query):
    if resource == 'books':
        return [{'code': book['book_code'], 'name': book['company_name']} for book in local_api('/api/v1/books')]
    book = query.get('book', [''])[0]
    if not book or len(book) > 50 or not all(character.isascii() and (character.isdigit() or character == '-') for character in book):
        raise DatabaseRequestError(400, 'Select a valid company book.')
    patients_endpoint = '/api/v1/doctor-desk/patients'
    if resource == 'patients':
        return [{'id': row['id'], 'name': row.get('name') or row['id'], 'number': row.get('patientId') or row['id']}
                for row in local_api(patients_endpoint, book) if (row.get('consultation') or {}).get('drugs')]
    patient = query.get('patient', [''])[0]
    if not patient or len(patient) > 250:
        raise DatabaseRequestError(400, 'Select a patient with a saved prescription.')
    return local_api(f'{patients_endpoint}/{quote(patient, safe="")}/prescription', book)


class LocalDesigner(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_content(self, status, body=b'', content_type='text/plain; charset=utf-8'):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "connect-src 'self'; img-src 'self' data: blob:; font-src 'self' data: blob:; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def endpoint(self):
        prefix = f'/{self.server.token}/'
        if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}' or not self.path.startswith(prefix):
            return None
        self.server.last_request = time.monotonic()
        return self.path.removeprefix(prefix)

    def do_GET(self):
        endpoint = self.endpoint()
        try:
            if endpoint == 'template':
                source = self.server.template if self.server.template.is_file() else ASSETS / 'prescription.mrt'
                with source.open('rb') as stream:
                    content = stream.read(MAX_TEMPLATE_SIZE + 1)
                if len(content) > MAX_TEMPLATE_SIZE:
                    self.send_content(413, b'Template is too large.')
                    return
                self.send_content(200, content, 'application/json')
            elif endpoint and urlsplit(endpoint).path in {'books', 'patients', 'prescription'}:
                request = urlsplit(endpoint)
                data = database_data(request.path, parse_qs(request.query))
                self.send_content(200, json.dumps(data).encode(), 'application/json')
            elif endpoint == 'configuration':
                config = {'license': os.environ.get('VITE_STIMULSOFT_LICENSE_KEY', '')}
                self.send_content(200, json.dumps(config).encode(), 'application/json')
            elif endpoint in FILES:
                self.send_content(200, (ASSETS / endpoint).read_bytes(), mimetypes.guess_type(endpoint)[0] or 'application/octet-stream')
            else:
                self.send_content(404)
        except DatabaseRequestError as error:
            self.send_content(error.status, str(error).encode('utf-8'))
        except OSError:
            self.send_content(500, b'Could not read the prescription template or designer files.')

    def do_POST(self):
        if self.endpoint() != 'template':
            self.send_content(404)
            return
        origin = f'http://127.0.0.1:{self.server.server_port}'
        if self.headers.get('Origin') != origin or self.headers.get('X-Prescription-Designer') != '1':
            self.send_content(403)
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= MAX_TEMPLATE_SIZE:
                self.send_content(413, b'Template is too large or empty.')
                return
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict) or not isinstance(payload.get('Pages'), dict) or not payload['Pages']:
                raise ValueError('Invalid MRT pages')
            content = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(content) > MAX_TEMPLATE_SIZE:
                self.send_content(413, b'Template is too large.')
                return
            target = self.server.template
            target.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as temp:
                staged = Path(temp) / target.name
                staged.write_bytes(content)
                staged.replace(target)
            self.send_content(204)
        except (ValueError, RecursionError):
            self.send_content(422, b'Could not save an invalid prescription template.')
        except OSError:
            self.send_content(500, b'Could not save to the E-Medic Data folder. Check write permissions.')


def main():
    output = project_root() / 'Data' / 'report_templates' / 'prescription.mrt'
    mimetypes.add_type('text/javascript', '.js')
    with ThreadingHTTPServer(('127.0.0.1', 0), LocalDesigner) as server:
        server.template = output
        server.token = token_urlsafe(24)
        server.last_request = time.monotonic()
        server.timeout = 5
        url = f'http://127.0.0.1:{server.server_port}/{server.token}/designer.html'
        if not webbrowser.open(url):
            raise RuntimeError('Could not open the designer in your default browser.')
        while time.monotonic() - server.last_request < 7200:
            server.handle_request()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), 'E-Medic Prescription Designer', 0x10)
