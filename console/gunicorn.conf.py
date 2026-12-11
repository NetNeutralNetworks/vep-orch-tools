"""Gunicorn config for the web service.

**One worker, many threads.** Flask-SocketIO runs in threading mode; long-polling
and WebSocket clients each hold a thread. Tasks run in the Celery worker, not here.
"""
bind = "0.0.0.0:5000"
workers = 1
worker_class = "gthread"
threads = 100
preload_app = False
# Slow boot (FAB permission sync): gunicorn's 30s default is too short.
timeout = 120
graceful_timeout = 30
accesslog = "-"
