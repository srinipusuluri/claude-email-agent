#!/usr/bin/env python3
"""
Email-to-Slack Agent
- Polls Gmail for new emails from a watched address
- Posts a notification to Slack #general
- Prompts to schedule a Google Calendar meeting with the sender
"""

import os
import sys
import time
import base64
from datetime import datetime, timedelta
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar",
]
SLACK_CHANNEL = "#general"
CREDENTIALS_FILE = "credentials.json"  # GCP OAuth client secret download
TOKEN_FILE = "token.json"              # auto-generated after first auth
POLL_INTERVAL_SECONDS = 60


# ---------------------------------------------------------------------------
# Google Auth
# ---------------------------------------------------------------------------
def get_google_creds() -> Credentials:
    creds = None
    if Path(TOKEN_FILE).exists():
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not Path(CREDENTIALS_FILE).exists():
                print(
                    f"\n[ERROR] {CREDENTIALS_FILE} not found.\n"
                    "Download your OAuth 2.0 client secret from GCP Console and save it as credentials.json\n"
                    "See SETUP.md for instructions."
                )
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return creds


# ---------------------------------------------------------------------------
# Gmail
# ---------------------------------------------------------------------------
def fetch_emails(gmail, watch_address: str, since: datetime) -> list[dict]:
    """Return new messages from watch_address that arrived after `since`."""
    after_epoch = int(since.timestamp())
    query = f"from:{watch_address} after:{after_epoch}"
    try:
        res = gmail.users().messages().list(userId="me", q=query).execute()
    except HttpError as e:
        print(f"  [Gmail error] {e}")
        return []

    msgs = res.get("messages", [])
    emails = []
    for msg in msgs:
        detail = gmail.users().messages().get(
            userId="me", id=msg["id"], format="full"
        ).execute()
        headers = {h["name"]: h["value"] for h in detail["payload"]["headers"]}

        body = _extract_body(detail["payload"])
        emails.append(
            {
                "id": msg["id"],
                "subject": headers.get("Subject", "(no subject)"),
                "from": headers.get("From", watch_address),
                "date": headers.get("Date", ""),
                "body": body[:500],
            }
        )
    return emails


def _extract_body(payload: dict) -> str:
    if "parts" in payload:
        for part in payload["parts"]:
            if part.get("mimeType") == "text/plain":
                data = part.get("body", {}).get("data", "")
                if data:
                    return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
    data = payload.get("body", {}).get("data", "")
    if data:
        return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
    return ""


def _parse_sender_email(from_header: str) -> str:
    """Extract bare email from 'Name <email>' or plain 'email'."""
    if "<" in from_header and ">" in from_header:
        return from_header.split("<")[1].split(">")[0].strip()
    return from_header.strip()


# ---------------------------------------------------------------------------
# Slack
# ---------------------------------------------------------------------------
def post_to_slack(client: WebClient, email: dict) -> None:
    preview = email["body"][:300]
    if len(email["body"]) > 300:
        preview += "…"

    text = (
        f":email: *New email from* `{email['from']}`\n"
        f"*Subject:* {email['subject']}\n"
        f"*Date:* {email['date']}\n"
        f"*Preview:*\n{preview}"
    )
    try:
        client.chat_postMessage(channel=SLACK_CHANNEL, text=text)
        print(f"  Posted to Slack {SLACK_CHANNEL}: {email['subject']}")
    except SlackApiError as e:
        print(f"  [Slack error] {e.response['error']}")


# ---------------------------------------------------------------------------
# Google Calendar
# ---------------------------------------------------------------------------
def prompt_schedule_meeting(cal, sender_email: str, email_subject: str) -> None:
    """Ask the user interactively whether to schedule a meeting."""
    print(f"\n  Schedule a Google Calendar meeting with {sender_email}? [y/N]: ", end="", flush=True)
    answer = sys.stdin.readline().strip().lower()
    if answer != "y":
        print("  Skipping calendar invite.")
        return

    print(f"  Meeting title [{email_subject}]: ", end="", flush=True)
    title = sys.stdin.readline().strip() or email_subject

    print("  Meeting date (YYYY-MM-DD, default = tomorrow): ", end="", flush=True)
    date_str = sys.stdin.readline().strip()
    if date_str:
        try:
            meeting_date = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            print("  Invalid date format — defaulting to tomorrow.")
            meeting_date = datetime.now() + timedelta(days=1)
    else:
        meeting_date = datetime.now() + timedelta(days=1)

    print("  Meeting time in 24h format (HH:MM, default = 10:00): ", end="", flush=True)
    time_str = sys.stdin.readline().strip() or "10:00"
    try:
        hour, minute = map(int, time_str.split(":"))
    except ValueError:
        print("  Invalid time — defaulting to 10:00.")
        hour, minute = 10, 0

    print("  Your timezone (e.g. America/New_York, default = America/New_York): ", end="", flush=True)
    timezone = sys.stdin.readline().strip() or "America/New_York"

    start = meeting_date.replace(hour=hour, minute=minute, second=0, microsecond=0)
    end = start + timedelta(hours=1)

    event_body = {
        "summary": title,
        "description": f"Meeting requested after receiving email: {email_subject}",
        "start": {"dateTime": start.isoformat(), "timeZone": timezone},
        "end": {"dateTime": end.isoformat(), "timeZone": timezone},
        "attendees": [{"email": sender_email}],
        "sendUpdates": "all",
    }
    try:
        created = cal.events().insert(calendarId="primary", body=event_body).execute()
        print(f"  Meeting created: {created.get('htmlLink')}")
    except HttpError as e:
        print(f"  [Calendar error] {e}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    print("=" * 50)
    print("  Email → Slack Agent")
    print("=" * 50)

    # --- Slack token check ---
    slack_token = os.environ.get("SLACK_BOT_TOKEN")
    if not slack_token:
        print(
            "\n[ERROR] SLACK_BOT_TOKEN environment variable not set.\n"
            "See SETUP.md for how to create a Slack app and get your token."
        )
        sys.exit(1)

    # --- Ask which address to watch ---
    print("\nEnter the sender email address to watch for: ", end="", flush=True)
    watch_address = sys.stdin.readline().strip()
    if not watch_address or "@" not in watch_address:
        print("[ERROR] A valid email address is required.")
        sys.exit(1)

    print(f"\nConfiguration:")
    print(f"  Watching emails from : {watch_address}")
    print(f"  Posting to Slack     : {SLACK_CHANNEL}")
    print(f"  Poll interval        : {POLL_INTERVAL_SECONDS}s")
    print(f"\nAuthenticating with Google (a browser window will open if needed)...")

    creds = get_google_creds()
    gmail = build("gmail", "v1", credentials=creds)
    cal = build("calendar", "v3", credentials=creds)
    slack = WebClient(token=slack_token)

    seen_ids: set[str] = set()
    # On first poll include emails from the last 5 minutes so we catch anything recent
    last_check = datetime.now() - timedelta(minutes=5)

    print("\nAgent running. Press Ctrl+C to stop.\n")

    while True:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Checking Gmail for mail from {watch_address}…")

        emails = fetch_emails(gmail, watch_address, last_check)
        new_emails = [e for e in emails if e["id"] not in seen_ids]

        if not new_emails:
            print("  No new emails found.")
        else:
            for email in new_emails:
                seen_ids.add(email["id"])
                print(f"\n  [NEW] Subject: {email['subject']}")
                post_to_slack(slack, email)
                sender = _parse_sender_email(email["from"])
                prompt_schedule_meeting(cal, sender, email["subject"])

        last_check = datetime.now()

        try:
            time.sleep(POLL_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            print("\nAgent stopped.")
            sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nAgent stopped.")
        sys.exit(0)
