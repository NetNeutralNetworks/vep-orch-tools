"""WSGI entry point for gunicorn (``gunicorn -c gunicorn.conf.py wsgi:app``).

Flask-SocketIO wraps ``app.wsgi_app``, so serving the Flask app serves Socket.IO
too. ``run.py`` is the development server (reloader, debugger).
"""
from app import app  # noqa: F401
