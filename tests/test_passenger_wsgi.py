"""passenger_wsgi.py: aplikasi dibuat lazy & dibuat ulang per proses (aman untuk fork LiteSpeed/Passenger)."""

import io
import runpy
import sys

from aldef.core.config import SOURCE_ROOT


def _call(app, path="/healthz"):
    out = {}

    def start_response(status, headers, exc_info=None):
        out["status"] = status

    environ = {"REQUEST_METHOD": "GET", "PATH_INFO": path, "QUERY_STRING": "", "SERVER_NAME": "test",
               "SERVER_PORT": "80", "wsgi.url_scheme": "http", "wsgi.input": io.BytesIO(b""),
               "wsgi.errors": sys.stderr, "SERVER_PROTOCOL": "HTTP/1.1", "wsgi.version": (1, 0),
               "wsgi.multithread": False, "wsgi.multiprocess": True, "wsgi.run_once": False}
    body = b"".join(app(environ, start_response))
    return out["status"], body


def test_lazy_and_rebuilt_after_fork(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'p.db').as_posix()}")
    from aldef.core.db import make_engine, upgrade
    upgrade(make_engine(f"sqlite:///{(tmp_path / 'p.db').as_posix()}"))

    created = []
    import aldef.web.app as webapp
    real = webapp.create_app
    monkeypatch.setattr(webapp, "create_app", lambda *a, **k: created.append(1) or real(*a, **k))

    mod = runpy.run_path(str(SOURCE_ROOT / "passenger_wsgi.py"))
    assert created == []                      # tidak dibuat saat file di-load (proses induk)
    app = mod["application"]
    status, body = _call(app)
    assert status.startswith("200") and b'"db":true' in body
    assert len(created) == 1
    _call(app)
    assert len(created) == 1                  # proses sama → dipakai ulang

    import os
    monkeypatch.setattr(os, "getpid", lambda: 987654)  # simulasi proses anak hasil fork
    status, _ = _call(app)
    assert status.startswith("200") and len(created) == 2
    assert os.environ["OPENBLAS_NUM_THREADS"] == "1"
