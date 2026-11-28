"""Entry point dashboard untuk cPanel "Setup Python App" (Phusion Passenger, WSGI).

Di cPanel: Application root = folder project ini, Application startup file = passenger_wsgi.py,
Application Entry point = application. FastAPI (ASGI) dibungkus a2wsgi agar jalan di Passenger.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("ALDEF_HOME", HERE)  # config/ dan .env dibaca dari folder ini

from a2wsgi import ASGIMiddleware  # noqa: E402

from aldef.web.app import create_app  # noqa: E402

application = ASGIMiddleware(create_app())
