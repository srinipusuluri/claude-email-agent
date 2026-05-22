# Setup Guide — Email → Slack Agent

## Prerequisites

- Python 3.11+
- A Google Cloud Platform (GCP) project
- A Slack workspace where you can add apps

---

## Step 1 — Install dependencies

```bash
pip install -r requirements.txt
```

---

## Step 2 — Enable Google APIs in GCP

1. Go to [console.cloud.google.com](https://console.cloud.google.com)
2. Create a new project (or select an existing one)
3. Go to **APIs & Services → Library** and enable:
   - **Gmail API**
   - **Google Calendar API**
4. Go to **APIs & Services → OAuth consent screen**
   - Choose **External** (or Internal if your account is a Google Workspace)
   - Fill in App name (e.g. `Email Slack Agent`) and your email
   - Add scopes:
     - `https://www.googleapis.com/auth/gmail.readonly`
     - `https://www.googleapis.com/auth/calendar`
   - Add yourself as a **Test User**
5. Go to **APIs & Services → Credentials**
   - Click **Create Credentials → OAuth client ID**
   - Application type: **Desktop app**
   - Download the JSON → save it as **`credentials.json`** in the project folder

---

## Step 3 — Create a Slack App and Bot Token

1. Go to [api.slack.com/apps](https://api.slack.com/apps) → **Create New App → From scratch**
2. Name it (e.g. `Email Alert Bot`) and pick your workspace
3. Go to **OAuth & Permissions → Scopes → Bot Token Scopes**, add:
   - `chat:write`
   - `chat:write.public` (so the bot can post to #general without being invited)
4. Click **Install to Workspace** → copy the **Bot User OAuth Token** (starts with `xoxb-`)
5. Export it in your shell:

```bash
export SLACK_BOT_TOKEN="xoxb-your-token-here"
```

Or add it to a `.env` file and load it:

```bash
# .env
SLACK_BOT_TOKEN=xoxb-your-token-here
```

```bash
export $(grep -v '^#' .env | xargs)
```

---

## Step 4 — Run the agent

```bash
python email_slack_agent.py
```

On first run, a browser window will open asking you to authorize your Google account.
The token is saved to `token.json` and reused on subsequent runs.

The agent will ask:

```
Enter the sender email address to watch for: boss@example.com
```

Then it polls Gmail every 60 seconds. When a matching email arrives it:
1. Posts the subject + preview to Slack **#general**
2. Asks you interactively whether to schedule a Google Calendar meeting with the sender

---

## File overview

| File | Purpose |
|---|---|
| `email_slack_agent.py` | Main agent |
| `requirements.txt` | Python dependencies |
| `credentials.json` | GCP OAuth client secret (you download this) |
| `token.json` | Auto-generated on first auth — do not commit |
| `SETUP.md` | This file |

> **Security note:** Add `credentials.json` and `token.json` to `.gitignore` — they contain sensitive credentials.

---

## Adjusting poll interval

Edit `POLL_INTERVAL_SECONDS` at the top of `email_slack_agent.py`:

```python
POLL_INTERVAL_SECONDS = 60  # change to 30, 120, etc.
```

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `credentials.json not found` | Download from GCP Console (Step 2) |
| `SLACK_BOT_TOKEN not set` | Export the env var (Step 3) |
| `Access Not Configured` | Enable Gmail API / Calendar API in GCP |
| `invalid_grant` | Delete `token.json` and re-auth |
| Bot can't post to #general | Add `chat:write.public` scope and reinstall app |
