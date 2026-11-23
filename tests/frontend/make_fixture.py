"""Writes api.json: real API responses from a seeded throwaway database (with a ticketed match that has VIP), used by test.js."""
import json
import os
import sys
import tempfile
from datetime import date, time, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
os.environ["MAVUMBI_DB_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "fixture.db")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import db, seed  # noqa: E402
from app.models import Sport  # noqa: E402
from app.services import auth, events, seating, webshop  # noqa: E402
from web.main import create_app  # noqa: E402
from web.settings import WebSettings  # noqa: E402

db.init_db()
with db.session_scope() as s:
    seed.seed_reference_data(s)
    mgr = auth.create_user(s, "mgr1", "password123", "manager").id
    ev = events.create_event(s, s.scalar(select(Sport).where(Sport.name == "Football")).id, "Derby Day",
                             date.today() + timedelta(days=10), "Mavumbi Grounds", "Nyali FC", 300)
    webshop.set_ticketing(s, ev.id, 50)
    seating.set_event_plan(s, ev.id, time(15, 0), 2000, 25, mgr)
client = TestClient(create_app(WebSettings()))
out = {k: client.get(f"/api/{k}").json() for k in ("config", "events", "merchandise")}
json.dump(out, open(os.path.join(os.path.dirname(__file__), "api.json"), "w"))
print("api.json written:", {k: len(v) if isinstance(v, list) else "ok" for k, v in out.items()})
