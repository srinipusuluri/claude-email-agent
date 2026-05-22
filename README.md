# Enterprise Agent: Gmail → Slack → Google Calendar

**Status:** Working  
**Stack:** Python 3.11+ · Gmail API · Slack SDK · Google Calendar API · GCP OAuth 2.0  
**Author:** Built with Claude Code

---

## Table of Contents

1. [What This Agent Does](#1-what-this-agent-does)
2. [Architecture Overview](#2-architecture-overview)
3. [Agent Flow Diagram](#3-agent-flow-diagram)
4. [Source Code Walkthrough](#4-source-code-walkthrough)
   - [Configuration Block](#41-configuration-block)
   - [Google OAuth Layer](#42-google-oauth-layer)
   - [Gmail Module](#43-gmail-module)
   - [Slack Module](#44-slack-module)
   - [Google Calendar Module](#45-google-calendar-module)
   - [Main Loop (Agent Brain)](#46-main-loop-agent-brain)
5. [Agent Structure](#5-agent-structure)
6. [Data Flow](#6-data-flow)
7. [APIs Used](#7-apis-used)
8. [File Reference](#8-file-reference)
9. [How to Run](#9-how-to-run)
10. [Extending the Agent](#10-extending-the-agent)

---

## 1. What This Agent Does

This is a **polling agent** that monitors a Gmail inbox for incoming emails from a specific sender. When a matching email arrives, it:

1. **Detects** the new email via the Gmail API (polls every 60 seconds)
2. **Notifies** your Slack workspace by posting the email subject and body preview to `#general`
3. **Prompts** you interactively to schedule a Google Calendar meeting with the sender, and creates the event with an email invite if you say yes

The agent runs as a persistent CLI process — start it once and it keeps watching until you press `Ctrl+C`.

---

## 2. Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    Email → Slack Agent                      │
│                                                             │
│  ┌──────────┐     ┌──────────────┐     ┌─────────────────┐ │
│  │  Gmail   │────▶│  Agent Core  │────▶│  Slack #general │ │
│  │   API    │     │  (main loop) │     │    (WebClient)  │ │
│  └──────────┘     └──────┬───────┘     └─────────────────┘ │
│                          │                                  │
│                          ▼                                  │
│                   ┌──────────────┐                          │
│                   │   Google     │                          │
│                   │  Calendar    │                          │
│                   │    API       │                          │
│                   └──────────────┘                          │
│                                                             │
│  Auth layer: GCP OAuth 2.0 (shared token for Gmail + Cal)  │
└─────────────────────────────────────────────────────────────┘
```

### Components

| Component | Technology | Purpose |
|---|---|---|
| Gmail poller | `google-api-python-client` | Fetch new emails from a specific sender |
| OAuth handler | `google-auth-oauthlib` | Authenticate with GCP once, cache token |
| Slack poster | `slack-sdk` | Post email notifications to a channel |
| Calendar creator | `google-api-python-client` | Create meetings and send invites |
| Agent loop | Python `while True` + `time.sleep` | Drive the polling cycle |

---

## 3. Agent Flow Diagram

```
START
  │
  ▼
Ask: "Which email address to watch?"
  │
  ▼
Validate SLACK_BOT_TOKEN env var
  │
  ▼
Google OAuth (browser popup on first run, token.json reused after)
  │
  ▼
Build API clients: Gmail · Calendar · Slack
  │
  ▼
┌─────────────────────────────────────┐
│           POLL LOOP (every 60s)     │
│                                     │
│  Query Gmail:                       │
│  from:<address> after:<timestamp>   │
│         │                           │
│         ▼                           │
│  Any new emails not yet seen?       │
│     NO ──▶ sleep 60s ──▶ loop       │
│     YES                             │
│         │                           │
│         ▼                           │
│  Post to Slack #general             │
│  (subject + body preview)           │
│         │                           │
│         ▼                           │
│  Prompt: Schedule meeting? [y/N]    │
│     N ──▶ skip ──▶ next email       │
│     Y                               │
│         │                           │
│         ▼                           │
│  Collect: title · date · time · tz  │
│         │                           │
│         ▼                           │
│  Create Calendar event              │
│  Send invite to sender              │
│         │                           │
│         └──▶ sleep 60s ──▶ loop     │
└─────────────────────────────────────┘
  │
  ▼
Ctrl+C → graceful exit
```

---

## 4. Source Code Walkthrough

### 4.1 Configuration Block

```python
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar",
]
SLACK_CHANNEL = "#general"
CREDENTIALS_FILE = "credentials.json"
TOKEN_FILE = "token.json"
POLL_INTERVAL_SECONDS = 60
```

**What it does:**

- `SCOPES` declares what permissions to request from Google. `gmail.readonly` allows reading emails without being able to send or delete. `calendar` allows creating and modifying calendar events.
- `CREDENTIALS_FILE` is the OAuth client secret downloaded from GCP — it tells Google which app is requesting access.
- `TOKEN_FILE` is auto-generated on first login and caches the access + refresh tokens so the browser doesn't re-open on every run.
- `POLL_INTERVAL_SECONDS` controls how frequently Gmail is checked. 60 seconds is a safe default that stays well within Gmail API quotas (250 quota units/user/second).

---

### 4.2 Google OAuth Layer

```python
def get_google_creds() -> Credentials:
    creds = None
    if Path(TOKEN_FILE).exists():
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return creds
```

**What it does:**

This implements the standard **Google OAuth 2.0 Desktop App flow**:

1. Check if `token.json` already exists (previous login)
2. If the cached token is expired but has a refresh token → silently refresh it (no browser)
3. If no token exists at all → open browser for the user to grant consent → save the result
4. Return valid `Credentials` that both the Gmail and Calendar API clients will share

The same credentials object is passed to both `build("gmail", ...)` and `build("calendar", ...)` — a single login covers both APIs.

---

### 4.3 Gmail Module

#### `fetch_emails()` — the query engine

```python
def fetch_emails(gmail, watch_address: str, since: datetime) -> list[dict]:
    after_epoch = int(since.timestamp())
    query = f"from:{watch_address} after:{after_epoch}"
    res = gmail.users().messages().list(userId="me", q=query).execute()
    msgs = res.get("messages", [])

    emails = []
    for msg in msgs:
        detail = gmail.users().messages().get(
            userId="me", id=msg["id"], format="full"
        ).execute()
        headers = {h["name"]: h["value"] for h in detail["payload"]["headers"]}
        body = _extract_body(detail["payload"])
        emails.append({ "id", "subject", "from", "date", "body" })
    return emails
```

**What it does:**

- Builds a Gmail search query using the same syntax as the Gmail search box: `from:address after:unix_epoch`
- The `list()` call returns only message IDs — lightweight
- For each ID, `get(..., format="full")` fetches the full message including headers and body
- Headers are parsed into a dictionary for easy access to Subject, From, Date

#### `_extract_body()` — MIME body parser

```python
def _extract_body(payload: dict) -> str:
    if "parts" in payload:                          # multipart email
        for part in payload["parts"]:
            if part.get("mimeType") == "text/plain":
                data = part.get("body", {}).get("data", "")
                if data:
                    return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
    data = payload.get("body", {}).get("data", "")  # simple plain text email
    if data:
        return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
    return ""
```

**What it does:**

Gmail encodes email bodies in **Base64 URL-safe** encoding. Emails can be:
- **Simple** — single `body.data` field (plain text only)
- **Multipart** — a `parts` array with separate text/plain and text/html parts

This function handles both formats and always returns the plain text version.

#### `_parse_sender_email()` — header normalizer

```python
def _parse_sender_email(from_header: str) -> str:
    if "<" in from_header and ">" in from_header:
        return from_header.split("<")[1].split(">")[0].strip()
    return from_header.strip()
```

The `From` header often looks like `"John Doe <john@example.com>"`. This strips the display name and returns just `john@example.com` for use in the Calendar invite.

---

### 4.4 Slack Module

```python
def post_to_slack(client: WebClient, email: dict) -> None:
    text = (
        f":email: *New email from* `{email['from']}`\n"
        f"*Subject:* {email['subject']}\n"
        f"*Date:* {email['date']}\n"
        f"*Preview:*\n{preview}"
    )
    client.chat_postMessage(channel=SLACK_CHANNEL, text=text)
```

**What it does:**

Uses the Slack `chat.postMessage` API with **Slack mrkdwn** formatting (`:emoji:`, `*bold*`, backticks). The body is capped at 300 characters to keep the Slack message readable.

**Bot requirements:** The bot needs either:
- `chat:write` scope + manually invited to the channel (`/invite @BotName`)
- `chat:write.public` scope to post to any public channel without an invite

---

### 4.5 Google Calendar Module

```python
def prompt_schedule_meeting(cal, sender_email: str, email_subject: str) -> None:
    # Collect: title, date (YYYY-MM-DD), time (HH:MM), timezone
    event_body = {
        "summary": title,
        "description": f"Meeting requested after receiving email: {email_subject}",
        "start": {"dateTime": start.isoformat(), "timeZone": timezone},
        "end":   {"dateTime": end.isoformat(),   "timeZone": timezone},
        "attendees": [{"email": sender_email}],
        "sendUpdates": "all",
    }
    created = cal.events().insert(calendarId="primary", body=event_body).execute()
```

**What it does:**

1. Interactively collects meeting details from stdin (title, date, time, timezone)
2. Constructs a Calendar event object with ISO 8601 datetime strings
3. `attendees` adds the sender — Google Calendar automatically sends them an email invite
4. `sendUpdates: "all"` triggers email notifications to all attendees
5. The meeting is always 1 hour long (configurable by editing `timedelta(hours=1)`)

---

### 4.6 Main Loop (Agent Brain)

```python
seen_ids: set[str] = set()
last_check = datetime.now() - timedelta(minutes=5)

while True:
    emails = fetch_emails(gmail, watch_address, last_check)
    new_emails = [e for e in emails if e["id"] not in seen_ids]

    for email in new_emails:
        seen_ids.add(email["id"])
        post_to_slack(slack, email)
        sender = _parse_sender_email(email["from"])
        prompt_schedule_meeting(cal, sender, email["subject"])

    last_check = datetime.now()
    time.sleep(POLL_INTERVAL_SECONDS)
```

**What it does:**

Two deduplication mechanisms work together:
- `last_check` timestamp → Gmail query only returns emails newer than the last poll
- `seen_ids` set → in-memory guard against processing the same email twice if it appears in overlapping query windows

The agent starts with `last_check = now - 5 minutes` so any email that arrived just before startup is caught on the first poll.

---

## 5. Agent Structure

```
claude-portal/
│
├── email_slack_agent.py          ← Main agent (single file)
│   │
│   ├── get_google_creds()        ← OAuth 2.0 flow, token caching
│   ├── fetch_emails()            ← Gmail API query + message parsing
│   ├── _extract_body()           ← Base64 + MIME body decoder
│   ├── _parse_sender_email()     ← From header normalizer
│   ├── post_to_slack()           ← Slack message formatter + sender
│   ├── prompt_schedule_meeting() ← Interactive Calendar event creator
│   └── main()                   ← Startup, config, poll loop
│
├── credentials.json              ← GCP OAuth client secret (you download)
├── token.json                    ← Auto-generated on first auth (gitignored)
├── requirements.txt              ← Python dependencies
├── .gitignore                    ← Excludes credentials + token
├── SETUP.md                      ← Step-by-step setup guide
└── EnterpriseAgent-Slack-Google-Instructions.md  ← This file
```

### Function responsibility map

```
main()
  ├── validates SLACK_BOT_TOKEN
  ├── reads watch_address from stdin
  ├── calls get_google_creds()
  │     ├── reads token.json (if exists)
  │     ├── refreshes token silently (if expired)
  │     └── runs browser OAuth flow (if no token)
  ├── builds gmail, cal, slack clients
  └── runs poll loop
        ├── fetch_emails()
        │     ├── builds Gmail query string
        │     ├── calls Gmail API list + get
        │     └── calls _extract_body() per message
        ├── post_to_slack()
        │     └── calls Slack chat.postMessage
        └── prompt_schedule_meeting()
              ├── collects user input from stdin
              └── calls Calendar API events.insert
```

---

## 6. Data Flow

```
Gmail API response (raw)
        │
        ▼
  message["payload"]["headers"]  ──▶  Subject, From, Date
  message["payload"]["body"]     ──▶  _extract_body()  ──▶  plain text
        │
        ▼
  email dict: { id, subject, from, date, body }
        │
        ├──▶  post_to_slack()
        │         └── Slack mrkdwn message ──▶ #general
        │
        └──▶  prompt_schedule_meeting()
                  ├── stdin: title, date, time, timezone
                  └── Calendar API ──▶ event created + invite sent
```

---

## 7. APIs Used

### Gmail API
- **Endpoint:** `users.messages.list` — search with `from:` and `after:` filters
- **Endpoint:** `users.messages.get` — fetch full message including headers and body
- **Scope:** `gmail.readonly` (read-only, cannot send or delete)
- **Quota:** 250 units/user/second · `list` = 5 units · `get` = 5 units

### Slack Web API
- **Method:** `chat.postMessage` — post a formatted message to a channel
- **Auth:** Bot User OAuth Token (`xoxb-...`)
- **Required scopes:** `chat:write` + `chat:write.public` (or channel invite)

### Google Calendar API
- **Endpoint:** `events.insert` — create a new calendar event
- **Scope:** `calendar` (read + write)
- **sendUpdates: "all"** — triggers email invites to attendees automatically

---

## 8. File Reference

| File | Description | Committed? |
|---|---|---|
| `email_slack_agent.py` | Main agent source | Yes |
| `requirements.txt` | `pip` dependencies | Yes |
| `SETUP.md` | Setup guide | Yes |
| `credentials.json` | GCP OAuth client secret | **No** (gitignored) |
| `token.json` | Cached Google access token | **No** (gitignored) |
| `.env` | Slack token env file | **No** (gitignored) |

---

## 9. How to Run

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Place credentials.json from GCP in this folder

# 3. Set Slack token
export SLACK_BOT_TOKEN="xoxb-your-token"

# 4. Run
python email_slack_agent.py
```

```
==================================================
  Email → Slack Agent
==================================================

Enter the sender email address to watch for: boss@example.com

Configuration:
  Watching emails from : boss@example.com
  Posting to Slack     : #general
  Poll interval        : 60s

Authenticating with Google (a browser window will open if needed)...

Agent running. Press Ctrl+C to stop.

[16:30:00] Checking Gmail for mail from boss@example.com…
  No new emails found.
[16:31:00] Checking Gmail for mail from boss@example.com…

  [NEW] Subject: Project update
  Posted to Slack #general: Project update

  Schedule a Google Calendar meeting with boss@example.com? [y/N]: y
  Meeting title [Project update]: Sync call
  Meeting date (YYYY-MM-DD, default = tomorrow): 2026-05-23
  Meeting time in 24h format (HH:MM, default = 10:00): 14:00
  Your timezone (e.g. America/New_York, default = America/New_York): America/Chicago
  Meeting created: https://calendar.google.com/event?eid=...
```

---

## 10. Extending the Agent

| Enhancement | How |
|---|---|
| Watch multiple senders | Change `watch_address` to a list; loop `fetch_emails` per address |
| Post to a different Slack channel | Change `SLACK_CHANNEL = "#your-channel"` |
| Change poll frequency | Change `POLL_INTERVAL_SECONDS` |
| Run as a background service | Use `nohup python email_slack_agent.py &` or a `systemd` unit |
| Filter by subject keyword | Add `subject` field check in the main loop before calling `post_to_slack` |
| Persistent seen IDs across restarts | Write `seen_ids` to a local JSON file and load on startup |
| Add webhook instead of polling | Use Gmail Push Notifications via Google Cloud Pub/Sub |
| Multi-user / enterprise | Move credentials + token to a secrets manager (GCP Secret Manager, AWS Secrets Manager) |
