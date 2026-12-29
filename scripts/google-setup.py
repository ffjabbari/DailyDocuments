#!/usr/bin/env python3
"""One-time: store your Google OAuth client (from Google Cloud console) as DailyDocuments settings. The secret is typed hidden and saved
encrypted (SSM SecureString); it is never printed or written to a file. Steps before this: Docs2 card 056, "DailyDocuments: connect Google".
  .venv/bin/python scripts/google-setup.py            ask for the client ID and secret, save them
  .venv/bin/python scripts/google-setup.py --check    show whether they are set (last 4 characters of the ID only)
"""
from __future__ import annotations
import getpass
import os
import sys
for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
    os.environ.pop(k, None)
import boto3  # noqa: E402
PREFIX = "/daily/dailydocuments/"
REDIRECT = "https://ffjconsultingllc.com/docs2/dailydocuments/api/google/callback"


def main(argv: list[str]) -> int:
    ssm = boto3.Session(profile_name="website-deploy", region_name="us-east-1").client("ssm")
    if "--check" in argv:
        for name, secure in (("google/client-id", False), ("secret/google/client-secret", True), ("secret/google/refresh-token", True)):
            try:
                v = ssm.get_parameter(Name=PREFIX + name, WithDecryption=not secure)["Parameter"]["Value"]
                print(f"{name}: set" + ("" if secure else f" (...{v[-4:]})"))
            except ssm.exceptions.ParameterNotFound:
                print(f"{name}: not set")
        return 0
    print(f"Redirect URI to enter in the Google console:\n  {REDIRECT}\n")
    cid = input("Client ID (ends with .apps.googleusercontent.com): ").strip()
    if not cid.endswith(".apps.googleusercontent.com"):
        print("That doesn't look like a Google OAuth client ID. Nothing saved.")
        return 1
    secret = getpass.getpass("Client secret (hidden): ").strip()
    if len(secret) < 10:
        print("That secret looks too short. Nothing saved.")
        return 1
    ssm.put_parameter(Name=PREFIX + "google/client-id", Value=cid, Type="String", Overwrite=True)
    ssm.put_parameter(Name=PREFIX + "secret/google/client-secret", Value=secret, Type="SecureString", Overwrite=True)
    print(f"Saved (client ID ...{cid[-4:]}). Allow a minute, then open https://ffjconsultingllc.com/docs2/dailydocuments/ and click Connect Google.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
