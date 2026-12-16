"""WebSocket hub: keeps track of connected browsers and sends messages to the right ones."""
import json
import threading
from datetime import date, datetime
from decimal import Decimal


def json_default(o):
    if isinstance(o, datetime):
        return o.isoformat() + "Z"      # all times are stored in UTC
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    raise TypeError("Not serialisable: {!r}".format(type(o)))


def dumps(obj):
    return json.dumps(obj, default=json_default, separators=(",", ":"))


class Client:
    def __init__(self, ws, user_id=None, role=None, hospital_id=None):
        self.ws = ws
        self.user_id = user_id
        self.role = role
        self.hospital_id = hospital_id
        self.last_location_at = 0.0
        self._lock = threading.Lock()

    def send(self, text):
        with self._lock:
            self.ws.send(text)


class Hub:
    def __init__(self):
        self._clients = set()
        self._lock = threading.Lock()

    def add(self, client):
        with self._lock:
            self._clients.add(client)

    def remove(self, client):
        with self._lock:
            self._clients.discard(client)

    def count(self):
        with self._lock:
            return len(self._clients)

    def emit(self, message, users=(), roles=(), hospital_id=None):
        """Send `message` to: the listed user ids, everyone in `roles`, or a hospital's board."""
        users = {u for u in users if u is not None}
        text = dumps(message)
        with self._lock:
            targets = list(self._clients)
        for c in targets:
            hit = (
                (c.user_id is not None and c.user_id in users)
                or (c.role in roles and c.role != "hospital")
                or (hospital_id is not None and c.role == "hospital" and c.hospital_id == hospital_id)
            )
            if not hit:
                continue
            try:
                c.send(text)
            except Exception:
                self.remove(c)


hub = Hub()
