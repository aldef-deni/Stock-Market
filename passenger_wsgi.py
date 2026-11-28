"""Entry point dashboard untuk cPanel "Setup Python App" (Passenger / LiteSpeed lswsgi, WSGI).

Di cPanel: Application root = folder project ini, Application startup file = passenger_wsgi.py,
Application Entry point = application. FastAPI (ASGI) dibungkus a2wsgi.

PENTING: aplikasi dibuat LAZY per proses. LiteSpeed/Passenger bisa memuat file ini di proses
induk lalu fork ke proses anak; thread event-loop a2wsgi dan pool koneksi database TIDAK ikut
ter-fork dengan benar, sehingga request menggantung. Karena itu aplikasi dibuat ulang bila PID
berubah (pertama kali dipakai di setiap proses).
"""

import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("ALDEF_HOME", HERE)  # config/ dan .env dibaca dari folder ini

# Batasi thread library numerik (CloudLinux LVE membatasi jumlah proses/thread per akun).
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

_lock = threading.Lock()
_app = None
_pid = None


def _get_app():
    global _app, _pid
    pid = os.getpid()
    if _app is None or _pid != pid:
        with _lock:
            if _app is None or _pid != pid:
                from a2wsgi import ASGIMiddleware

                from aldef.web.app import create_app

                _app = ASGIMiddleware(create_app())
                _pid = pid
    return _app


def application(environ, start_response):
    return _get_app()(environ, start_response)
