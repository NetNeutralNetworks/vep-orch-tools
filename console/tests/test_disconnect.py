"""A browser connection that goes away, without saying so first, leaves nothing behind."""
import json

import fakeredis

from app import app, live, shell, socketio


def test_disconnect_hangs_up_the_shell_and_forgets_the_connection(monkeypatch):
    redis = fakeredis.FakeRedis()
    monkeypatch.setattr(shell, "_redis", lambda: redis)
    # Signing in is not what is tested here.
    monkeypatch.setitem(socketio.server.handlers["/"], "connect", lambda *_args: None)
    sids = []
    monkeypatch.setitem(socketio.server.handlers["/"], "test_sid", lambda sid, *_: sids.append(sid))
    client = socketio.test_client(app)
    client.emit("test_sid")
    sid, = sids
    monkeypatch.setitem(shell._sessions, sid, "session-1")
    monkeypatch.setitem(shell._sessions, "other", "session-2")
    monkeypatch.setitem(live._last_asked, (sid, "device_wan_result"), 1.0)
    monkeypatch.setitem(live._last_asked, ("other", "device_wan_result"), 1.0)

    client.disconnect()

    assert [json.loads(m) for m in redis.lrange(shell._key("session-1"), 0, -1)] == [{"t": "close"}]
    assert shell._sessions == {"other": "session-2"}
    assert list(live._last_asked) == [("other", "device_wan_result")]
    assert not redis.exists(shell._key("session-2"))
