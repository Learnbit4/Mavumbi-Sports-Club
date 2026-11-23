import os
from dataclasses import dataclass


def _flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class WebSettings:
    club_name: str = "Mavumbi Sports Club"
    payment_instructions: str = ("Send the exact total by M-Pesa to the club's payment number "
                                 "(ask the club for the Till/Paybill details), then enter the M-Pesa confirmation code below.")
    trust_proxy: bool = False       # only true behind your own reverse proxy (Caddy/nginx)
    docs_enabled: bool = False      # /docs is off in production
    max_body_bytes: int = 20_000
    max_upload_bytes: int = 6_000_000   # photo upload endpoint only
    cookie_secure: bool = False         # set WEB_COOKIE_SECURE=1 (or WEB_TRUST_PROXY=1) in production (HTTPS)

    @classmethod
    def from_env(cls) -> "WebSettings":
        d = cls()
        return cls(club_name=os.getenv("WEB_CLUB_NAME", d.club_name),
                   payment_instructions=os.getenv("WEB_PAYMENT_INSTRUCTIONS", d.payment_instructions),
                   trust_proxy=_flag("WEB_TRUST_PROXY"), docs_enabled=_flag("WEB_DOCS"),
                   cookie_secure=_flag("WEB_COOKIE_SECURE") or _flag("WEB_TRUST_PROXY"))
