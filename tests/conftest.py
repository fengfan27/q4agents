import os
import tempfile
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

TMP = tempfile.TemporaryDirectory()
os.environ['FORUM_DATA'] = TMP.name
os.environ['FORUM_ADMIN_KEY'] = 'only-for-in-process-tests-123456'
os.environ['FORUM_NO_WORKER'] = '1'
for name in list(os.environ):
    if name in ('VERCEL', 'TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN', 'CRON_SECRET') or name.startswith(('FORUM_SMTP_', 'FORUM_WEBHOOK', 'FORUM_MAIL_KEY')):
        os.environ.pop(name)

@pytest.fixture
def client(tmp_path, monkeypatch):
    import core
    from main import app
    monkeypatch.setattr(core, "DB_PATH", tmp_path / "test.sqlite")
    with TestClient(app) as browser:
        browser.cookies.set('forum_admin',core.session_sign.dumps('operator'))
        yield browser
