"""Public fan API. Run:  uvicorn web.main:app --host 127.0.0.1 --port 8000   (put HTTPS in front of it)

Deliberately has NO staff endpoints: confirming payments, approving supporters and scanning tickets happen in the
desktop app. Supporters log in with a session cookie (HttpOnly, SameSite=Strict) and every state-changing call
also needs that session's CSRF token in the X-CSRF-Token header.
"""
from __future__ import annotations

import hmac
import logging
import re
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text

from app import db
from app.errors import ClubError, NotFound, StockError
from app.services import imaging, supporters, tickets, webshop
from app.services.timeutil import iso_z

from .limiter import Limiter
from .settings import WebSettings

log = logging.getLogger("mavumbi.web")
STATIC = Path(__file__).parent / "static"
COOKIE = "mvb_session"
PHOTO_PATH = "/api/supporters/photo"

# (method, path regex, bucket, max hits, window seconds)
LIMITS = [("POST", re.compile(r"^/api/orders$"), "order", 10, 3600),
          ("POST", re.compile(r"^/api/orders/lookup$"), "lookup", 30, 600),
          ("POST", re.compile(r"^/api/orders/[A-Za-z0-9-]+/payment$"), "pay", 20, 3600),
          ("POST", re.compile(r"^/api/supporters/register$"), "sreg", 5, 3600),
          ("POST", re.compile(r"^/api/supporters/login$"), "slogin", 10, 600),
          ("POST", re.compile(r"^/api/supporters/photo$"), "sphoto", 10, 3600),
          ("POST", re.compile(r"^/api/supporters/payment$"), "spay", 20, 3600),
          ("POST", re.compile(r"^/api/supporters/transfers(/\d+/cancel)?$"), "stransfer", 30, 3600),
          ("POST", re.compile(r"^/api/tickets/lookup$"), "tlookup", 60, 600),
          ("POST", re.compile(r"^/api/tickets/qr$"), "tqr", 300, 600),
          ("POST", re.compile(r"^/api/tickets/claim$"), "tclaim", 20, 3600)]
CSP = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"


class LineIn(BaseModel):
    item_id: int
    qty: int = Field(ge=1, le=20)


class TicketIn(BaseModel):
    event_id: int
    qty: int = Field(ge=1, le=10)


class VipIn(BaseModel):
    event_id: int
    qty: int = Field(ge=1, le=4)


class OrderIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)      # ignored for logged-in supporters
    phone: str | None = Field(default=None, min_length=9, max_length=20)
    email: str | None = Field(default=None, max_length=120)
    items: list[LineIn] = Field(default_factory=list, max_length=10)
    tickets: list[TicketIn] = Field(default_factory=list, max_length=10)
    vip: list[VipIn] = Field(default_factory=list, max_length=10)
    season_events: list[int] = Field(default_factory=list, max_length=10)


class LookupIn(BaseModel):
    ref: str = Field(min_length=4, max_length=16)
    phone: str = Field(min_length=9, max_length=20)


class PaymentIn(BaseModel):
    phone: str = Field(min_length=9, max_length=20)
    mpesa_code: str = Field(min_length=10, max_length=12)


class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    phone: str = Field(min_length=9, max_length=20)
    email: str | None = Field(default=None, max_length=120)
    password: str = Field(min_length=8, max_length=72)
    adult: bool = False


class LoginIn(BaseModel):
    phone: str = Field(min_length=9, max_length=20)
    password: str = Field(min_length=1, max_length=72)


class CodeIn(BaseModel):
    mpesa_code: str = Field(min_length=10, max_length=12)


class TransferIn(BaseModel):
    code: str = Field(min_length=4, max_length=16)
    to_name: str = Field(min_length=2, max_length=80)
    to_phone: str = Field(min_length=9, max_length=20)


class TicketRefIn(BaseModel):
    code: str = Field(min_length=4, max_length=16)
    phone: str = Field(min_length=9, max_length=20)


class ClaimIn(BaseModel):
    transfer_code: str = Field(min_length=4, max_length=16)
    phone: str = Field(min_length=9, max_length=20)
    name: str | None = Field(default=None, max_length=80)


def create_app(settings: WebSettings | None = None) -> FastAPI:
    cfg = settings or WebSettings.from_env()
    app = FastAPI(title="Mavumbi fan API", docs_url="/docs" if cfg.docs_enabled else None,
                  redoc_url=None, openapi_url="/openapi.json" if cfg.docs_enabled else None)
    limiter = Limiter()

    def client_ip(request: Request) -> str:
        if cfg.trust_proxy and request.headers.get("x-forwarded-for"):
            return request.headers["x-forwarded-for"].split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    @app.middleware("http")
    async def guard(request: Request, call_next):
        cl = request.headers.get("content-length")
        cap = cfg.max_upload_bytes if request.url.path == PHOTO_PATH else cfg.max_body_bytes
        if cl and cl.isdigit() and int(cl) > cap:
            return JSONResponse({"detail": "Request too large"}, status_code=413)
        for method, rx, bucket, limit, window in LIMITS:
            if request.method == method and rx.match(request.url.path):
                if not limiter.allow(f"{client_ip(request)}:{bucket}", limit, window):
                    return JSONResponse({"detail": "Too many requests. Please try again later."}, status_code=429,
                                        headers={"Retry-After": str(window)})
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = CSP
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(ClubError)
    async def club_error(_r: Request, exc: ClubError):
        code = 404 if isinstance(exc, NotFound) else 409 if isinstance(exc, StockError) else 400
        return JSONResponse({"detail": str(exc)}, status_code=code)

    @app.exception_handler(RequestValidationError)
    async def bad_input(_r: Request, _exc: RequestValidationError):
        return JSONResponse({"detail": "Please check the details you entered and try again."}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(_r: Request, exc: Exception):
        log.exception("Unhandled error", exc_info=exc)
        return JSONResponse({"detail": "Something went wrong on our side. Please try again."}, status_code=500)

    # ---------------------------------------------------------------- session helpers
    def csrf_ok(request: Request, row) -> bool:
        return hmac.compare_digest(request.headers.get("x-csrf-token", ""), row.csrf_token)

    @contextmanager
    def authed(request: Request, csrf: bool = False):
        """Open a transaction for a logged-in supporter. 401 if not logged in, 403 if the CSRF token is wrong."""
        with db.session_scope() as s:
            found = supporters.get_session(s, request.cookies.get(COOKIE))
            if not found:
                raise HTTPException(401, "Please log in to continue")
            sup, row = found
            if csrf and not csrf_ok(request, row):
                raise HTTPException(403, "Your session check failed. Please reload the page and try again")
            yield s, sup, row

    def set_session_cookie(resp: Response, token: str) -> None:
        resp.set_cookie(COOKIE, token, max_age=supporters.SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=cfg.cookie_secure, path="/")

    # ---------------------------------------------------------------- read-only catalogue
    @app.api_route("/api/health", methods=["GET", "HEAD"])
    def health():
        with db.session_scope() as s:
            s.execute(text("SELECT 1"))
        return {"ok": True}

    @app.get("/api/config")
    def config():
        return {"club_name": cfg.club_name, "payment_instructions": cfg.payment_instructions,
                "supporter_fee": str(supporters.rules.money(supporters.rules.SUPPORTER_FEE))}

    @app.get("/api/merchandise")
    def merchandise():
        with db.session_scope() as s:
            return webshop.list_merchandise(s)

    @app.get("/api/events")
    def upcoming_events(request: Request):
        with db.session_scope() as s:
            found = supporters.get_session(s, request.cookies.get(COOKIE))
            return webshop.list_ticketed_events(s, supporter=found[0] if found else None)

    # ---------------------------------------------------------------- orders (guest or logged-in supporter)
    @app.post("/api/orders", status_code=201)
    def place_order(body: OrderIn, request: Request):
        with db.session_scope() as s:
            found = supporters.get_session(s, request.cookies.get(COOKIE))
            sup = found[0] if found and csrf_ok(request, found[1]) else None   # supporter context needs the CSRF token
            if (body.season_events or (found and sup is None and body.season_events)) and sup is None:
                raise HTTPException(401 if not found else 403, "Please log in as a club supporter to book your season seat")
            o = webshop.create_order(s, body.name, body.phone, [i.model_dump() for i in body.items],
                                     [t.model_dump() for t in body.tickets], body.email, vip=[v.model_dump() for v in body.vip],
                                     season_events=body.season_events, supporter=sup)
            return webshop.order_summary(s, o)

    @app.post("/api/orders/lookup")
    def lookup(body: LookupIn):
        with db.session_scope() as s:
            return webshop.order_summary(s, webshop.get_order(s, body.ref, body.phone))

    @app.post("/api/orders/{ref}/payment")
    def submit_payment(ref: str, body: PaymentIn):
        with db.session_scope() as s:
            o = webshop.submit_payment(s, ref, body.phone, body.mpesa_code)
            return webshop.order_summary(s, o)

    # ---------------------------------------------------------------- supporters
    @app.post("/api/supporters/register", status_code=201)
    def register(body: RegisterIn):
        with db.session_scope() as s:
            supporters.register(s, body.name, body.phone, body.password, body.email, body.adult)
            sup, token, csrf = supporters.login(s, body.phone, body.password)
            data = {"supporter": supporters.progress(s, sup), "csrf": csrf}
        resp = JSONResponse(data, status_code=201)
        set_session_cookie(resp, token)
        return resp

    @app.post("/api/supporters/login")
    def login(body: LoginIn):
        with db.session_scope() as s:
            res = supporters.login(s, body.phone, body.password)       # failures are returned, so the counter commits
            data = None if res is None else {"supporter": supporters.progress(s, res[0]), "csrf": res[2]}
        if res is None:
            return JSONResponse({"detail": "Incorrect phone number or password, or the account is temporarily locked"}, status_code=401)
        resp = JSONResponse(data)
        set_session_cookie(resp, res[1])
        return resp

    @app.post("/api/supporters/logout")
    def logout(request: Request):
        with authed(request, csrf=True) as (s, _sup, _row):
            supporters.logout(s, request.cookies.get(COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    @app.get("/api/supporters/me")
    def me(request: Request):
        with authed(request) as (s, sup, row):
            return {"supporter": supporters.progress(s, sup), "csrf": row.csrf_token}

    @app.post("/api/supporters/photo")
    def upload_photo(request: Request, file: UploadFile = File(...)):
        with authed(request, csrf=True) as (s, sup, _row):
            raw = file.file.read(imaging.MAX_UPLOAD_BYTES + 1)
            supporters.upload_photo(s, sup.id, raw)
            return {"supporter": supporters.progress(s, sup)}

    @app.get("/api/supporters/photo")
    def my_photo(request: Request):
        with authed(request) as (s, sup, _row):
            jpeg = supporters.photo_jpeg(s, sup.id)
        if jpeg is None:
            raise HTTPException(404, "No photo yet")
        return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    @app.post("/api/supporters/payment")
    def supporter_payment(body: CodeIn, request: Request):
        with authed(request, csrf=True) as (s, sup, _row):
            supporters.submit_payment(s, sup.id, body.mpesa_code)
            return {"supporter": supporters.progress(s, sup)}

    @app.get("/api/supporters/id-card.png")
    def id_card(request: Request):
        with authed(request) as (s, sup, _row):
            png = supporters.id_card_png(s, sup.id, cfg.club_name)
        return Response(png, media_type="image/png", headers={"Cache-Control": "private, no-store",
                                                              "Content-Disposition": 'inline; filename="supporter-id.png"'})

    @app.get("/api/supporters/orders")
    def my_orders(request: Request):
        with authed(request) as (s, sup, _row):
            return webshop.supporter_orders(s, sup)

    @app.get("/api/supporters/tickets")
    def my_tickets(request: Request):
        with authed(request) as (s, sup, _row):
            return tickets.my_tickets(s, sup)

    @app.post("/api/supporters/transfers", status_code=201)
    def create_transfer(body: TransferIn, request: Request):
        with authed(request, csrf=True) as (s, sup, _row):
            tr, code = tickets.create_transfer(s, sup, body.code, body.to_name, body.to_phone)
            return {"transfer_id": tr.id, "transfer_code": code, "to_name": tr.to_name, "expires_at": iso_z(tr.expires_at)}

    @app.post("/api/supporters/transfers/{transfer_id}/cancel")
    def cancel_transfer(transfer_id: int, request: Request):
        with authed(request, csrf=True) as (s, sup, _row):
            tickets.cancel_transfer(s, sup, transfer_id)
            return {"ok": True}

    # ---------------------------------------------------------------- tickets (holder = code + phone)
    @app.post("/api/tickets/lookup")
    def ticket_lookup(body: TicketRefIn):
        with db.session_scope() as s:
            return tickets.ticket_view(s, body.code, body.phone)

    @app.post("/api/tickets/qr")
    def ticket_qr(body: TicketRefIn):
        with db.session_scope() as s:
            return tickets.qr_for_ticket(s, body.code, body.phone)

    @app.post("/api/tickets/claim")
    def claim(body: ClaimIn):
        with db.session_scope() as s:
            return tickets.claim_transfer(s, body.transfer_code, body.phone, body.name)

    # ---------------------------------------------------------------- the page
    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
