"""Development server (compose.dev.yml): reloader and debugger."""
from app import app, socketio

socketio.run(app, host="0.0.0.0", port=5000, debug=True, allow_unsafe_werkzeug=True)  # noqa: S104, S201
