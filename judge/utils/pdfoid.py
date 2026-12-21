import base64
import logging
import os
import tempfile

import requests
from django.conf import settings
from django.utils.translation import gettext

logger = logging.getLogger('judge.problem.pdf')


PDFOID_URL = settings.DMOJ_PDF_PDFOID_URL
PDF_RENDERING_ENABLED = PDFOID_URL is not None


def is_valid_pdf(path):
    try:
        if os.path.getsize(path) < 5:
            return False
        with open(path, 'rb') as f:
            return b'%PDF' in f.read(1024)
    except OSError:
        return False


def write_pdf_atomic(path, content):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.pdf-', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def render_pdf(*, title: str, html: str, footer: bool = False) -> bytes:
    if not PDF_RENDERING_ENABLED:
        raise RuntimeError("pdfoid is not configured, can't render PDFs")

    if footer:
        footer_template = (
            '<center style="margin: 0 auto; font-family: Segoe UI; font-size: 10px">' +
            gettext('Page {page_number} of {total_pages}') +
            '</center>')
    else:
        footer_template = None

    response = requests.post(
        PDFOID_URL,
        data={
            'html': html,
            'title': title,
            'footer-template': footer_template,
            'wait-for-class': 'math-loaded',
            'wait-for-duration-secs': 15,
        },
        timeout=60,
    )

    response.raise_for_status()
    data = response.json()

    if not data['success']:
        raise RuntimeError(data['error'])

    pdf = base64.b64decode(data['pdf'])
    if b'%PDF' not in pdf[:1024]:
        raise RuntimeError('PDF renderer returned invalid content')
    return pdf
