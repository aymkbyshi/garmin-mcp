"""Interactive one-time Garmin login. Run locally (handles MFA), then ship the tokens to the server.

uv run garmin-login
"""

from __future__ import annotations

import getpass
import os
import sys

from garminconnect import Garmin

from garmin_mcp.garmin_client import token_path


def main() -> None:
    email = os.getenv("GARMIN_EMAIL") or input("Garmin email: ").strip()
    password = os.getenv("GARMIN_PASSWORD") or getpass.getpass("Garmin password: ")

    path = token_path()
    api = Garmin(email=email, password=password, prompt_mfa=lambda: input("MFA code: ").strip())
    # login() writes refreshed tokens to `path` (0600).
    api.login(tokenstore=str(path))
    api.client.dump(str(path))

    print(f"\nLogged in as: {api.get_full_name()}", file=sys.stderr)
    print(f"Tokens saved to: {path}", file=sys.stderr)
    print(
        "\nTo deploy, set the server secret GARMIN_TOKENS to the file contents, e.g.:\n"
        f'  fly secrets set GARMIN_TOKENS="$(cat {path})"\n'
        "Treat this value like a password: it grants access to your Garmin account.",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
