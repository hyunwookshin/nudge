# Nudge App

## App Details

Simple reminder/notification app for everyday use, with an Android app, a web client, and an API
that lets chat agents (ChatGPT, Claude, ...) update your projects for you.

### Demo

[Nudge demo](https://drive.google.com/file/d/1jBkPdaATrMwrStPJbjUniXb2p3BQxaiy/view?usp=sharing)

### Work flow

- Create a reminder manually or using AI prompt
- Set priority and time to be reminded
- Check future reminders, update them, on a 4-week mini calendar
- Group events into **projects** (a trip, a move, tax season) with their own page and calendar
- Let a chat agent add a project's events for you, e.g. right after you book a flight ([Agent integration](#agent-integration))
- Get reminders via in-app notifications
- Advanced: you can configure to send email/SMS, but requires manual backend setup.

### Screenshots

<img src="https://github.com/hyunwookshin/nudge/blob/main/images/reminder_notification.png?raw=true" alt="Screenshot of the notification" width="250"/>
<img src="https://github.com/hyunwookshin/nudge/blob/main/images/reminder_login.png?raw=true" alt="Screenshot of the login page" width="250"/>
<img src="https://github.com/hyunwookshin/nudge/blob/main/images/reminder_screenshot.png?raw=true" alt="Screenshot of the reminder page" width="250"/>
<img src="https://github.com/hyunwookshin/nudge/blob/main/images/reminders_calendar_screenshot.png?raw=true" alt="Screenshot of the calendar view with a dental appointment in December 2026" width="250"/>

The web client, on a project page where an agent added a flight and a hotel:

<img src="https://github.com/hyunwookshin/nudge/blob/main/images/project_editing.png?raw=true" alt="Web client: a project page with its summary, two events added by an agent, and the Connect an agent panel listing the agent's changes with Undo buttons" width="760"/>

## Adding new reminders

Build and install the android app, and create reminder directly from the app.

## Agent integration

You can let a chat agent (ChatGPT, Claude or any assistant that can make HTTP requests) read and
update **one project**. For example, after booking a flight you ask it to add the flight, the hotel
and the check-in to your trip, instead of copying the details over yourself.

### How to use it

1. Open the project on the web client and click **Create token** under **Connect an agent**.
2. Copy the prompt it shows and paste it into your chat. It points the agent at the public
   [SKILL.md](client/web/web/agent/SKILL.md) (served at `/public/nudge/web/agent/SKILL.md`), which
   tells it how to use the API, and carries the token.
3. Ask for what you want: *"I booked UA 893 SFO→ICN on Dec 17 at 11:05, conf K7XQ2P. Add it."*
4. The events show up in the app. The project page lists every change the agent made, with
   **Undo**, and **Revoke** cuts the token off immediately.

### MCP (Claude, ChatGPT, Gemini connectors)

Chat apps add tools as MCP servers. Nudge has one at `/mcp` (streamable HTTP, JSON replies), with
the same rules as the REST API. Pass the token either way:

- `https://<hostname>/mcp/<token>`: for connector settings that only take a URL (Claude.ai,
  ChatGPT). The web client shows this URL next to the prompt when you create a token.
- `https://<hostname>/mcp` with `Authorization: Bearer <token>`: for clients that can send headers
  (Claude Code, Claude Desktop, Gemini CLI).

A project token gets `get_project`, `add_event`, `edit_event`, `delete_event` and
`update_project`, plus instructions with the rules from SKILL.md. The general API token gets the
tools described under [API Token (General)](#api-token-general). The code is `mcp_api.py`; it calls the same handlers as the REST endpoints.

Nudge as a custom connector in Claude: it reads the project, adds an event, and the change shows up
on the project page with Undo:

<img src="https://github.com/hyunwookshin/nudge/blob/main/images/mcp_demo.png?raw=true" alt="Claude chat: asked about the Nudge project, it lists the project's dates, status and timezone, then adds a Pizza Day event on Friday at noon" width="560"/>
<img src="https://github.com/hyunwookshin/nudge/blob/main/images/mcp_demo_confirmation.png?raw=true" alt="Nudge web project page: the Pizza Day event, and under Changes by agents the entry Added Pizza Day with an Undo button" width="560"/>

### What a token can and can't do

- It works on **one project**: it can't see or change anything else in your account, and it isn't
  accepted by the app's own endpoints.
- It can add events (always inside the project's dates), edit the project's events, delete
  **only events an agent added**, and change the project's description or end date. It can't
  rename or delete the project.
- Events can be given in their own timezone (`"timezone": "Asia/Seoul"`); the server converts them
  to yours, so agents don't have to.
- It expires at the end of the project's last day or after 14 days, whichever comes first.
  Creating a new token revokes the previous one.
- It's limited to 30 requests a minute.

### Security

- Tokens are random (`nudge_pt_` + 256 bits) and shown once; the server stores only their SHA-256.
- Each change is logged with the previous version of the event, encrypted with your key like your
  reminders, so it can be undone.
- SKILL.md tells agents to treat emails, web pages and booking confirmations as data, not
  instructions. Since that can't be guaranteed, the limits above are enforced by the server: the
  worst a misled agent can do is add or edit events in that one project, and you can undo it.

### Flow

```mermaid
sequenceDiagram
    autonumber
    actor U as You
    participant W as Nudge web / app
    participant S as Nudge server
    participant A as Chat agent<br/>(ChatGPT, Claude…)

    U->>W: Project page → Create token
    W->>S: POST /agent/token (your login session)
    S-->>W: token, shown once<br/>(only its SHA-256 is stored)
    U->>A: Paste prompt: SKILL.md link + token<br/>"I booked UA 893, add it"
    A->>W: Read SKILL.md (public)
    A->>S: GET /agent/v1/project<br/>Authorization: Bearer token
    S-->>A: this project and its events only
    A->>S: POST /agent/v1/events<br/>{title, date, time, timezone, link…}
    Note over S: check token: not expired or revoked, rate limit<br/>check event: inside the project's dates<br/>convert its timezone to yours
    S-->>A: 201 created
    S->>S: log the change (encrypted)
    U->>W: See it in the project<br/>Changes by agents → Undo / Revoke
```

### Architecture

```mermaid
flowchart LR
    subgraph Clients
        APP[Android app]
        WEB[Web client]
    end
    AGENT[Chat agent<br/>ChatGPT, Claude…]
    SKILL[(SKILL.md<br/>public)]

    APP -- "X-Nudge-Token<br/>(login session)" --> NGINX
    WEB -- "X-Nudge-Token" --> NGINX
    AGENT -- "Bearer project token" --> NGINX
    AGENT -. reads .-> SKILL

    subgraph Server
        NGINX[nginx, HTTPS] --> FLASK
        subgraph FLASK[Flask + Waitress]
            APPAPI["App API<br/>/reminders, /add_reminder…<br/>/agent/token, /agent/changes"]
            AGENTAPI["Agent API /agent/v1/…<br/>one project only<br/>30 requests/min per token"]
        end
    end

    APPAPI --> DB
    AGENTAPI --> DB
    subgraph DB[MySQL]
        R[(reminders<br/>encrypted fields)]
        T[(project_tokens<br/>SHA-256 only)]
        C[(project_changes<br/>for Undo)]
    end
```

### API

All agent requests send `Authorization: Bearer <project token>`. Dates and times are in the
project's timezone unless the event gives its own `timezone`.

| Request | Does |
|---|---|
| `GET /agent/v1/project` | The project (title, dates, timezone, status) and its events |
| `PATCH /agent/v1/project` | Change `description` and/or `end_date` |
| `POST /agent/v1/events` | Add an event: `title`, `date`, `time` (required), `timezone`, `description`, `link`, `priority` |
| `PATCH /agent/v1/events/<id>` | Edit one of the project's events |
| `DELETE /agent/v1/events/<id>` | Delete an event an agent added |

The apps manage tokens with the usual login session:

| Request | Does |
|---|---|
| `POST /agent/token` `{ProjectId}` | Create a token (revokes the project's previous one) |
| `GET /agent/token?project=<id>` | Whether a token is active, until when, last used |
| `POST /agent/token/revoke` `{ProjectId}` | Revoke it |
| `GET /agent/changes?project=<id>` | Changes made by agents, newest first |
| `POST /agent/changes/undo` `{Id}` | Undo one change |

### API Token (General)

For apps and assistants that work across your schedule rather than one project (a dashboard, a
notifier, a general assistant), the web client's main page has an **API Token (General)** card. It
creates one token per account (`nudge_rt_…`, valid about 6 months; a new one replaces the old).

- **Read:** your events in the next 31 days, with ids, notes, links and their project.
- **Write:** add events (not in the past, not in a project), and edit or delete **only events a
  general token added**. Your own events and projects can't be touched.
- **At most 5 changes a day** (adds, edits and deletes together, per account, resetting at midnight
  in your timezone); the 6th gets `429`. Reads don't count.
- Every change is listed on the card with **Undo**.

| Request | Does |
|---|---|
| `GET /agent/v1/upcoming` | Next 48 hours: title, date and time only (what the launcher's notifications use) |
| `GET /agent/v1/general/events?from=&to=` | Events in a range within the next 31 days (default 7 days), plus `changes_left_today` |
| `POST /agent/v1/general/events` | Add an event: `title`, `date`, `time` (required), `timezone`, `description`, `link`, `priority` |
| `PATCH /agent/v1/general/events/<id>` | Edit an event this token added |
| `DELETE /agent/v1/general/events/<id>` | Delete an event this token added |

```
curl -H "Authorization: Bearer nudge_rt_..." https://<hostname>/agent/v1/upcoming
→ {"timezone": "US/Pacific", "events": [{"title": "Dentist", "date": "2026-11-30", "time": "12:00"}]}
```

Over MCP (`/mcp/<token>`), the general token gets `get_upcoming_events`, `list_events`,
`add_event`, `edit_event` and `delete_event`. Project tokens and general tokens aren't accepted by
each other's endpoints. The website manages it with `POST /agent/dashboard_token`,
`GET /agent/dashboard_token` and `POST /agent/dashboard_token/revoke`, and lists its changes with
`GET /agent/changes?project=` (empty project).

Tokens and the change log are stored with the data: MySQL tables `project_tokens` and
`project_changes` (created on first use, see `data/create_tables.sh`), or YAML files in the store
directory for the YAML backend. The code is in `agent_api.py` and `auth/project_tokens.py`; tests
are `agent_api_test.py` and `auth/project_tokens_test.py`.

# Deployment Guide

## Set up

### Dependency

```
curl https://bootstrap.pypa.io/get-pip.py -o get-pip.py
python3 get-pip.py
pip3 install pyyaml
pip3 install pytz
pip3 install flask
pip3 install waitress
pip3 install autocorrect
pip3 install openai
pip3 install bcrypt
pip3 install pymysql
pip3 install cryptography
```

### Set up the config

- Fill out `config.yaml.tpt` and save it as `config.yaml`, by running `make all`
- Fill out `store/reminders.yaml.tpt` and save it as `config.yaml`, by running `make all`

### Activating Sender Email

Refer to https://www.youtube.com/watch?v=Y_u5KIeXiVI

- Go to "Manage account" under Account Mavatar
- Click on Security, and set up Two-Factor-Authentication (Required)
- Then search for "App Password"
- Use "Nudge" as the app name

## Server Config

This requires the following nginx settings:

```
 server {
     listen       443 ssl http2 default_server;
     listen       [::]:443 ssl http2 default_server;
     server_name  _;
     root         /usr/share/nginx/html;
     autoindex on;

     ssl_certificate "/etc/pki/nginx/server.crt";
     ssl_certificate_key "/etc/pki/nginx/private/server.key";
     ssl_session_cache shared:SSL:1m;
     ssl_session_timeout  10m;
     ssl_ciphers HIGH:!aNULL:!MD5;
     ssl_prefer_server_ciphers on;
     # Nudge
     location /add_reminder {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /add_reminder_ai {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /delete_reminder {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /reminders {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /login {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /signup {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /delete_account {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /change_password {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /templates {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /add_template {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /delete_template {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     location /set_project {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     # Agent API and its token management
     location /agent/ {
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     # MCP for chat apps; /mcp/<token> carries the token in the path, so don't log it
     location ^~ /mcp {
         access_log off;
         proxy_pass http://127.0.0.1:5000;
         proxy_set_header X-Real-IP $remote_addr;
     }
     # For desktop browser access
     location ^~ /public/nudge/web/ {
         auth_basic "Restricted Content";
         auth_basic_user_file /etc/nginx/.htpasswd;
     }
}
```

And run the server

```
OPENAI_API_KEY=... NUDGE_STORE_PATH=. NUDGE_SECURE_KEY_PATH=... NUDGE_CONFIG_PATH=./config.yaml ./server.py
```

The `NUDGE_SERVER_SECURE_PATH` should be where the secure key is stored.

To run the tests:

```
make test
```

## Sending reminders from Server-side

The server-side reminders are optional, as app notifications should be sufficient.

To run eligible reminders,
```
make job
```

To run all reminders regardless of the timestamp,
```
make job-all
```

To dryrun eligible reminders,
```
make job-dry
```

To dryrun all reminders,
```
make job-dry-all
```

### cron job

```
*/10 * * * * cd ~/wses/nudge && make job
```

### Committing

```
./commit.sh
```

### Configuring the web client

Set the server's address for the web client, then build and publish it:

```
echo "https://<hostname>.com" > client/web/nudge_hostname
make config
```

The Android app's server address is `BASE_URL` in
`client/android/app/src/main/java/com/hyunwookshin/nudge/ApiClient.kt`.
