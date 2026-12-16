"""Local login link — the operator's way into the review UI without a
mail (demo box, shadow operation, SMTP outage).

    python -m scripts.login_link chef@firma.at
    python -m scripts.login_link chef@firma.at --base-url https://angebote.firma.at

Prints ONE magic-link URL made by the same signed-token machinery as the
mailed link: single-use, valid MAGIC_LINK_MINUTES. Addresses outside
REVIEWER_EMAILS are refused — the allowlist stays the lock. Shell access
to the box IS the operator: the link is printed here, never sent or
exposed over the network."""

import argparse
import sys
from urllib.parse import urlparse

from app import auth
from app.config import settings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.login_link")
    ap.add_argument("email")
    ap.add_argument("--base-url", default=None,
                    help="Adresse der Oberfläche (Default: BASE_URL)")
    args = ap.parse_args(argv)

    email = args.email.strip().lower()
    if not settings.secret_key:
        print("FEHLER: SECRET_KEY fehlt in .env — ohne ihn gibt es keine "
              "Anmelde-Links", file=sys.stderr)
        return 2
    if not auth.is_allowed(email):
        print(f"FEHLER: {email} steht nicht in REVIEWER_EMAILS — kein "
              f"Anmelde-Link", file=sys.stderr)
        return 2
    base_url = args.base_url or settings.base_url
    parsed = urlparse(base_url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        print(f"FEHLER: ungültige Basis-Adresse {base_url!r} (http(s)://…)",
              file=sys.stderr)
        return 2
    print(auth.login_url(email, base_url))
    print(f"Einmal verwendbar, {settings.magic_link_minutes} Minuten "
          f"gültig.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
