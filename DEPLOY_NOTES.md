# DEPLOY_NOTES - Job Radar v2

Audience: a person (or a model writing a click-by-click guide) deploying Job Radar v2 on the homelab.
Everything needed is in this file. Commands are meant to be copied exactly.

Conventions:

- `VM$` = a shell on VM 101 (Ubuntu 24.04, Docker host, LAN IP `192.168.1.107`), logged in as the
  normal user that runs Docker.
- `PC` = any computer on the home LAN with a web browser.
- Values written `<LIKE_THIS>` must be replaced. Everything else is literal.
- Each part ends with **Done when**: do not continue until that check passes.

## 0. Read first: what has and has not been verified

| Item | State |
|---|---|
| Application code, parsers, rules, web pages | Automated tests pass (see STATUS.md). Server started and pages loaded by hand. |
| `docker compose build` of this image | **Not run by the builder** (no Docker daemon in the build sandbox). Part 5 is the first real build. If it fails, the error text is the thing to report. |
| Live Gmail IMAP, live Telegram, live OpenRouter, live Adzuna | **Not exercised live.** Covered by tests with fake servers only. Parts 7-10 are the first live runs. |
| Screens of Google, Telegram, OpenRouter, Adzuna | Described from general knowledge. Button labels may differ slightly; the goal of each step is stated so the right screen can be found. |
| FX rates, visa and Employment Pass figures in `config.yaml` | Placeholders from the project brief. Check them and fill in `last_reviewed`. |

## 1. Facts at a glance

### 1.1 Host layout

| Path on VM 101 | Content | Mounted in the container as |
|---|---|---|
| `/mnt/wd-ssd/jobradar/repo` | This repository, `docker-compose.yml`, `.env` | (build context only) |
| `/mnt/wd-ssd/jobradar/config` | `config.yaml`, `cv/*.md` | `/config` (read-only) |
| `/mnt/wd-ssd/jobradar/data` | `jobradar.db`, `backups/`, `raw_emails/`, marker file `.jobradar-data` | `/data` (read-write) |

### 1.2 Container

| Item | Value |
|---|---|
| Compose service / container name | `jobradar` / `jobradar` |
| Image | `jobradar:2` (built locally from `Dockerfile`, base `python:3.12-slim`) |
| Port inside the container | `8090` (fixed) |
| Published on the host | `${JOBRADAR_BIND_IP}:${JOBRADAR_PORT}` from `.env`, default `127.0.0.1:8090` (VM only, for curl checks) |
| URL | `https://jobradar.datanest.my.id` through Nginx Proxy Manager (Part 5A) |
| Runs as | `${JOBRADAR_UID}:${JOBRADAR_GID}` from `.env` (default `1000:1000`) |
| Limits | 1 CPU, 512 MB RAM |
| Restart policy | `unless-stopped` |
| Health check | `GET http://127.0.0.1:8090/healthz` returns `ok` |
| Docker networks | default compose network + the existing external `proxy-net` (NPM forwards to `http://jobradar:8090`). Not on `public-web-net`, not in the Cloudflare tunnel. |
| Timezone | `TZ=Asia/Makassar` and `app.timezone` in `config.yaml` |

### 1.3 Environment variables (`/mnt/wd-ssd/jobradar/repo/.env`)

| Variable | Required | Example | Used for |
|---|---|---|---|
| `HOST_DATA_DIR` | yes | `/mnt/wd-ssd/jobradar/data` | host path mounted at `/data` |
| `HOST_CONFIG_DIR` | yes | `/mnt/wd-ssd/jobradar/config` | host path mounted at `/config` |
| `JOBRADAR_BIND_IP` | yes | `127.0.0.1` | address the published port listens on; `127.0.0.1` = VM only |
| `JOBRADAR_PORT` | yes | `8090` | published port |
| `JOBRADAR_UID`, `JOBRADAR_GID` | yes | `1000`, `1000` | owner of the data folder (output of `id -u`, `id -g`) |
| `JOBRADAR_PASSWORD_VAROEK` | first start | 8+ characters | initial password for user `varoek`; read only when that user does not exist yet |
| `JOBRADAR_PASSWORD_PARTNER` | first start | 8+ characters | initial password for user `partner` |
| `OPENROUTER_API_KEY` | for AI grading | `sk-or-v1-...` | OpenRouter key (Part 9). Empty = grading off, rule scores only |
| `TELEGRAM_BOT_TOKEN` | for Telegram | `1234567890:AA...` | bot token (Part 8) |
| `TELEGRAM_CHAT_VAROEK` | for Telegram | `123456789` | Varoek's private chat ID |
| `TELEGRAM_CHAT_PARTNER` | for Telegram | `987654321` | Partner's private chat ID |
| `GMAIL_USER` | for email | `<DEDICATED>@gmail.com` | dedicated Gmail address (Part 7) |
| `GMAIL_APP_PASSWORD` | for email | 16 letters | Gmail App Password (spaces are ignored) |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | optional | | Adzuna API (Part 10) |
| `LOG_LEVEL` | no | `INFO` | `DEBUG` for more detail |

Set by `docker-compose.yml`, do not put in `.env`: `TZ=Asia/Makassar`, `JOBRADAR_CONFIG=/config/config.yaml`.

`.env` holds secrets. It is listed in `.gitignore` and `.dockerignore`. Never commit it.

### 1.4 Schedule (inside the app; there is no host cron entry)

All times are Asia/Makassar and are set under `schedule:` in `config.yaml`.

| Task | Default | Setting | What runs |
|---|---|---|---|
| feeds | 06:15 and 18:15 | `schedule.feeds_times` | fetch feeds/APIs, rule filter, AI grading, operator alerts |
| email | every 30 minutes | `schedule.email_every_minutes` | fetch mailbox (only when `email.enabled: true`), rule filter, AI grading, alerts |
| digest | 07:00 | `schedule.digest_time` | Telegram digest per person |
| backup | 02:00 | `schedule.backup_time` | SQLite backup to `/data/backups`, delete files older than `backup.retention_days` (14) |

The schedule is read at start. After changing it: `docker compose restart jobradar`.

### 1.5 Commands used below

Run from `/mnt/wd-ssd/jobradar/repo`:

```
docker compose exec jobradar python -m app check-config
docker compose exec jobradar python -m app run feeds
docker compose exec jobradar python -m app run email
docker compose exec jobradar python -m app run digest --force
docker compose exec jobradar python -m app run backup
docker compose exec jobradar python -m app test-telegram
docker compose exec jobradar python -m app reevaluate
docker compose exec jobradar python -m app set-password <USERNAME>
docker compose exec jobradar python -m app ingest-eml /data/<FILE>.eml --profile <partner|varoek>
```

## 2. Prerequisites

1. On `VM$`, confirm Docker and the compose plugin:
   ```
   docker --version
   docker compose version
   ```
2. Confirm the SSD is mounted and note its filesystem:
   ```
   findmnt -no SOURCE,FSTYPE /mnt/wd-ssd
   ```
   One line must be printed. If the type is `exfat`, `ntfs` or `vfat`, Unix ownership is fixed by the
   mount options; in that case skip the `chown` in Part 4 and set `JOBRADAR_UID`/`JOBRADAR_GID` to
   the uid/gid shown by `stat -c '%u %g' /mnt/wd-ssd`.
3. Confirm port 8090 is free:
   ```
   sudo ss -ltnp | grep ':8090 ' || echo "8090 is free"
   ```
   If it is taken, choose another port and use it for `JOBRADAR_PORT` and in `app.base_url`.
4. Note your user's ids (used in Part 4):
   ```
   id -u
   id -g
   ```

**Done when:** Docker prints a version, `findmnt` prints one line, and "8090 is free" is printed (or
another free port is chosen).

## 3. Remove Job Radar v1

v1 also lives under `/mnt/wd-ssd/jobradar`. It must be stopped and moved away first. Its exact
container name and folder layout are not known to this document, so identify them:

1. Find the v1 container:
   ```
   docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.Ports}}' | grep -i radar
   ```
2. Stop and remove it. If v1 was started with compose, from its folder:
   ```
   cd <V1_FOLDER> && docker compose down
   ```
   Otherwise: `docker rm -f <V1_CONTAINER_NAME>`.
3. Delete the old folder (no import from v1 is planned):
   ```
   sudo rm -rf /mnt/wd-ssd/jobradar
   ```
   Also remove any old images, volumes and networks with "radar" in the name (`docker images`,
   `docker volume ls`, `docker network ls`), and check `crontab -l` and `sudo crontab -l` for v1 entries.
4. Keep the Pi-hole entry and the NPM proxy host for `jobradar.datanest.my.id`: v2 reuses both (Part 5A).

**Done when:** `docker ps -a | grep -i radar` and `docker images | grep -i radar` print nothing and
`/mnt/wd-ssd/jobradar` does not exist.

## 4. Folders, repository, configuration files

1. Create the folders:
   ```
   sudo mkdir -p /mnt/wd-ssd/jobradar/repo /mnt/wd-ssd/jobradar/config /mnt/wd-ssd/jobradar/data
   sudo chown -R "$(id -u):$(id -g)" /mnt/wd-ssd/jobradar
   ```
2. Copy the zip to the VM. Either through the Samba share (`Z:\jobradar\` on the Windows PC is
   `/mnt/wd-ssd/jobradar/`) or with scp from the PC:
   ```
   scp jobradar-v2.1.zip <USER>@192.168.1.107:/mnt/wd-ssd/jobradar/
   ```
3. Unpack. The zip contains one top folder named `jobradar`:
   ```
   cd /mnt/wd-ssd/jobradar
   sudo apt-get install -y unzip
   unzip -q jobradar-v2.1.zip
   cp -a jobradar/. repo/
   rm -rf jobradar
   ```
4. Create the data marker. The app refuses to start without it, so an unmounted SSD can never cause
   silent writes to the VM's root disk:
   ```
   touch /mnt/wd-ssd/jobradar/data/.jobradar-data
   ```
5. Create the live configuration from the examples:
   ```
   cp /mnt/wd-ssd/jobradar/repo/config/config.example.yaml /mnt/wd-ssd/jobradar/config/config.yaml
   cp -r /mnt/wd-ssd/jobradar/repo/config/cv /mnt/wd-ssd/jobradar/config/cv
   cp /mnt/wd-ssd/jobradar/repo/.env.example /mnt/wd-ssd/jobradar/repo/.env
   chmod 600 /mnt/wd-ssd/jobradar/repo/.env
   ```
6. Edit `.env` (`nano /mnt/wd-ssd/jobradar/repo/.env`). For the first start set only these and leave
   the rest empty:
   ```
   HOST_DATA_DIR=/mnt/wd-ssd/jobradar/data
   HOST_CONFIG_DIR=/mnt/wd-ssd/jobradar/config
   JOBRADAR_BIND_IP=127.0.0.1
   JOBRADAR_PORT=8090
   JOBRADAR_UID=<output of id -u>
   JOBRADAR_GID=<output of id -g>
   JOBRADAR_PASSWORD_VAROEK=<a password, 8+ characters>
   JOBRADAR_PASSWORD_PARTNER=<a different password, 8+ characters>
   ```
   Do not put quotes around values. Save with Ctrl+O, Enter, Ctrl+X.
7. Edit `config.yaml` (`nano /mnt/wd-ssd/jobradar/config/config.yaml`). Required now:
   - `app.base_url`: keep `"https://jobradar.datanest.my.id"` (it also makes the login cookie HTTPS-only).
   - Starting without Partner: set `profiles.partner.enabled: false` and leave `JOBRADAR_PASSWORD_PARTNER`
     and `TELEGRAM_CHAT_PARTNER` empty. Her login, inbox, AI grading, digest and Gmail label are then
     ignored. To switch her on later, see Part 15.
   - `pii.names`: both first and last names, e.g. `["Firstname", "Lastname", "Firstname2", "Lastname2"]`.

   Recommended now or later (each is commented in the file): `company_groups.employer.names` and
   `tokens` (marked "verify and extend"), `fx.rates_to_idr` and `fx.last_reviewed`,
   `reference_figures`, role keywords, cities, salary minimums.

   Leave `email.enabled: false` and `sources.adzuna.enabled: false` until Parts 7 and 10.

**Done when:**
```
ls -la /mnt/wd-ssd/jobradar/data/.jobradar-data /mnt/wd-ssd/jobradar/config/config.yaml /mnt/wd-ssd/jobradar/config/cv /mnt/wd-ssd/jobradar/repo/.env /mnt/wd-ssd/jobradar/repo/docker-compose.yml
```
lists all five without "No such file".

## 5. Build and first start

1. Build (first time: a few minutes, downloads the Python base image and packages):
   ```
   cd /mnt/wd-ssd/jobradar/repo
   docker compose build
   ```
2. Validate the configuration before starting:
   ```
   docker compose run --rm --no-deps jobradar python -m app check-config
   ```
   Expected: one line starting with `config OK: 2 profiles, 3 enabled markets, ...`.
   A YAML or validation problem is printed with the path of the bad setting; fix `config.yaml` and repeat.
3. Run the test suite inside the image (no network is used):
   ```
   docker compose run --rm --no-deps -e JOBRADAR_NO_SCHEDULER=1 jobradar python -m pytest -q -p no:cacheprovider
   ```
   Expected: a last line like `NN passed`.
4. Start:
   ```
   docker compose up -d
   docker compose logs --tail 40 jobradar
   ```
   Expected in the log: `created users from .env passwords: ['varoek', 'partner']`,
   `scheduler started: [...]` and `Uvicorn running on http://0.0.0.0:8090`.

   If the log shows `FATAL: marker file /data/.jobradar-data is missing`, the data path is wrong or
   the SSD is not mounted: fix `HOST_DATA_DIR` / the mount and repeat Part 4 step 4.

   If the log shows `Permission denied` for `/data/...`: `JOBRADAR_UID`/`JOBRADAR_GID` do not own the
   data folder. Fix them (Part 2 step 2) and run `docker compose up -d` again.
5. Check health and the listening address:
   ```
   curl -s http://127.0.0.1:8090/healthz ; echo
   docker inspect --format '{{.State.Health.Status}}' jobradar
   sudo ss -ltnp | grep ':8090 '
   ```
   Expected: `ok`, then `healthy` (may say `starting` for the first 30 seconds), then one line
   showing `127.0.0.1:8090`.
6. Do Part 5A (Nginx Proxy Manager) now.
7. On `PC`, open `https://jobradar.datanest.my.id`. Log in as `varoek` with the password from `.env`.
   You land on "Varoek - Remote". If Partner is switched on, log out and in as `partner`: you land on her inbox.
8. Remove the two `JOBRADAR_PASSWORD_...` values from `.env` if you prefer not to keep them there.
   They are only read when a user does not exist yet. To change a password later:
   ```
   docker compose exec jobradar python -m app set-password partner
   ```

**Done when:** `/healthz` returns `ok`, the container is `healthy`, and every enabled user can log
in at `https://jobradar.datanest.my.id` from another device on the LAN.

## 5A. Nginx Proxy Manager and Pi-hole (jobradar.datanest.my.id)

1. Pi-hole already has the name; check it points to VM 101:
   ```
   nslookup jobradar.datanest.my.id 192.168.1.106
   ```
   Expected: `Address: 192.168.1.107`. If not found, on the Proxmox host run `pct enter 100`, add the
   line `address=/jobradar.datanest.my.id/192.168.1.107` to `/etc/dnsmasq.d/04-datanest-homelab.conf`,
   then `systemctl restart pihole-FTL` and `exit`.
2. Check that NPM and Job Radar share `proxy-net`:
   ```
   docker network inspect proxy-net --format '{{range .Containers}}{{.Name}} {{end}}'
   ```
   Expected: the list contains `jobradar` and the NPM container.
3. NPM web UI, **Hosts > Proxy Hosts**. If a `jobradar.datanest.my.id` host exists (from v1), click
   its three-dot menu, **Edit**; otherwise **Add Proxy Host**. Tab **Details**: Domain Names
   `jobradar.datanest.my.id`, Scheme `http`, Forward Hostname / IP `jobradar`, Forward Port `8090`,
   Block Common Exploits on, Websockets Support off, Access List `Publicly Accessible`.
   Tab **SSL**: the existing `*.datanest.my.id` wildcard certificate, Force SSL on, HTTP/2 Support on.
   **Save**.
4. From `VM$`:
   ```
   curl -sk --resolve jobradar.datanest.my.id:443:127.0.0.1 https://jobradar.datanest.my.id/healthz ; echo
   ```

**Done when:** the curl prints `ok` and `https://jobradar.datanest.my.id` shows the login page with a
valid padlock on `PC`. This name is local only (Pi-hole + Tailscale); it is not in the Cloudflare tunnel.

## 6. First data: public feeds

No key is needed for the default feeds.

1. Fetch now:
   ```
   cd /mnt/wd-ssd/jobradar/repo
   docker compose exec jobradar python -m app run feeds
   ```
   This prints JSON with one entry per source (`fetched`, `new`, `error`). It takes one to three minutes.
2. In the browser open **Sources**. Each enabled feed shows a last-run time and a jobs count.
   A feed with an error shows the error text; one failing feed does not stop the others.
3. Open **Varoek - Remote** and **Partner - Remote** (tab "Side income"). Jobs are listed with a score.
   The "Dropped" view shows what the rules removed and why.

**Done when:** the Sources page shows at least four feeds with status OK and at least one inbox lists jobs.

If the lists look wrong, edit keywords in `config.yaml`, then:
```
docker compose restart jobradar
docker compose exec jobradar python -m app reevaluate
```

## 7. Email alerts: dedicated Gmail over IMAP

Goal: the app reads one dedicated Gmail mailbox, read-only. Gmail labels `partner` and `varoek` decide
whose inbox a job goes to.

### 7.1 Dedicated Gmail account and App Password

1. Create (or choose) a Gmail account used only for job alerts: `<DEDICATED>@gmail.com`.
2. Signed in as that account, open `https://myaccount.google.com/security`. Under "How you sign in
   to Google" turn on **2-Step Verification** and finish its setup. App Passwords do not exist
   without it.
3. Open `https://myaccount.google.com/apppasswords`. App name: `Job Radar`. Click **Create**.
   Google shows a 16-letter password once. Copy it.
4. IMAP: in Gmail, gear icon, **See all settings**, tab **Forwarding and POP/IMAP**. If an
   "IMAP access" option is shown, select **Enable IMAP** and **Save Changes**. Newer accounts have
   IMAP always on and show no option.

### 7.2 Labels and filters in the dedicated Gmail

1. In Gmail's left sidebar click **Create new label** twice: `partner` and `varoek` (lower case,
   exactly these names; they must match `email.folders` in `config.yaml`).
2. Gear icon, **See all settings**, tab **Labels**: for both labels make sure **Show in IMAP** is ticked.
3. Tab **Filters and Blocked Addresses**, **Create a new filter**, one filter per person:

   | Filter | "To" field | Actions |
   |---|---|---|
   | Partner's forwarded LinkedIn alerts | `<PARTNER_PERSONAL_ADDRESS>` | Skip the Inbox; Apply the label `partner`; Never send it to Spam |
   | Varoek's forwarded LinkedIn alerts | `<VAROEK_PERSONAL_ADDRESS>` | Skip the Inbox; Apply the label `varoek`; Never send it to Spam |

   Auto-forwarded mail keeps its original "To" address, which is why this works.
4. Alerts created directly with the dedicated address (JobStreet, SEEK, Glints, Kalibrr,
   MyCareersFuture) all arrive addressed to the same mailbox, so name them so they can be told apart:
   every alert / saved search name starts with `W - ` for Partner or `V - ` for Varoek
   (e.g. `W - contract manager Perth`). Then add two more filters:

   | Filter | "Subject" field | Actions |
   |---|---|---|
   | Partner's direct alerts | `"W -" OR "W –"` | Skip the Inbox; Apply the label `partner` |
   | Varoek's direct alerts | `"V -" OR "V –"` | Skip the Inbox; Apply the label `varoek` |

   Mail that matches no filter stays in INBOX. The app still reads INBOX and uses the `W`/`V` prefix
   in the subject or body as a fallback; with no prefix the job is evaluated for both people.

### 7.3 Auto-forward LinkedIn alerts from each personal Gmail

LinkedIn sends alerts only to the account's own address. Do this once in **each** personal Gmail.

1. Gear icon, **See all settings**, tab **Forwarding and POP/IMAP**, **Add a forwarding address**,
   enter `<DEDICATED>@gmail.com`, confirm.
2. Google sends a confirmation code to the dedicated mailbox. Open it there, copy the code, paste it
   in the personal account's settings, **Verify**. Leave "Disable forwarding" selected (forwarding
   is done per filter, not for all mail).
3. Tab **Filters and Blocked Addresses**, **Create a new filter**:
   - From: `jobalerts-noreply@linkedin.com`
   - **Create filter**, tick **Forward it to** `<DEDICATED>@gmail.com`. Optionally tick
     **Skip the Inbox** to keep the personal inbox clean.
4. In LinkedIn (Jobs, **Preferences** / **Job alerts**) make sure each saved alert has email
   notifications on.

Use this automatic forward, not the manual "Forward" button: a manual forward rewrites the sender
and wraps the body. The parser handles a manual forward as a fallback but it is less reliable.

### 7.4 Turn email on in the app

1. Add to `/mnt/wd-ssd/jobradar/repo/.env`:
   ```
   GMAIL_USER=<DEDICATED>@gmail.com
   GMAIL_APP_PASSWORD=<the 16 letters>
   ```
2. In `/mnt/wd-ssd/jobradar/config/config.yaml` set `email.enabled: true`.
3. Recreate the container so the new `.env` is read (a plain restart does not re-read `.env`):
   ```
   cd /mnt/wd-ssd/jobradar/repo
   docker compose up -d --force-recreate
   ```
4. Fetch now:
   ```
   docker compose exec jobradar python -m app run email
   ```
   The JSON shows `"emails"`, `"jobs"`, `"new"` and `"errors"`. On the first run the last
   `email.initial_lookback_days` (7) days are read; afterwards only new mail.

**Done when:** `"errors": []`, the Sources page shows "IMAP mailbox" with status OK and a recent
time, and (once at least one alert has arrived) the table "Email alerts" lists the parser with a
"Last email" time and a jobs count.

Common errors:

| Message | Cause | Fix |
|---|---|---|
| `login failed: ... AUTHENTICATIONFAILED` | wrong address or App Password, or 2-Step Verification off | redo 7.1 |
| `cannot open folder/label 'partner'` | label missing, misspelled, or "Show in IMAP" unticked | redo 7.2 steps 1-2 |
| `GMAIL_USER / GMAIL_APP_PASSWORD not set in .env` | container not recreated | 7.4 step 3 |

### 7.5 When a parser breaks or a new sender appears

- A source flagged **parser_zero** on the Sources page means: an alert email with job links arrived
  and no jobs could be extracted, or only the generic fallback worked. Varoek also gets a Telegram alert.
- The raw email is kept for `email.keep_raw_days` (30) days in `/mnt/wd-ssd/jobradar/data/raw_emails/`.
  Send that `.eml` to whoever maintains the parser.
- To re-test a saved email by hand, copy it into the data folder and run:
  ```
  docker compose exec jobradar python -m app ingest-eml /data/<FILE>.eml --profile partner
  ```
- Parser state at delivery: LinkedIn, JobStreet and Indeed are tested on real samples; SEEK is
  untested (synthetic sample only); Glints, Kalibrr and MyCareersFuture use the generic fallback
  until real samples exist.

## 8. Telegram: one bot, two private chats

Create a **new** bot for Job Radar. Do not reuse the bot that n8n uses: n8n holds a webhook on it,
and the `getUpdates` step below does not work while a webhook is set.

1. In Telegram open a chat with **@BotFather**. Send `/newbot`. Give a display name
   (e.g. `Job Radar`) and a username ending in `bot` (e.g. `<SOMETHING>_jobradar_bot`).
   BotFather replies with the token, shaped `1234567890:AA...`. Copy it.
2. Varoek: open the new bot's chat (the `t.me/...` link in BotFather's reply), press **Start**
   (or send `/start`).
3. Partner: on her own phone and Telegram account, open the same bot and press **Start**.
   A bot cannot message a person who has never started it.
4. Read the chat IDs. In a browser on `PC` open (token pasted directly after `bot`, no space):
   ```
   https://api.telegram.org/bot<TOKEN>/getUpdates
   ```
   The JSON contains one `"message"` per person. In each, `"chat":{"id":123456789,"first_name":"..."}`:
   the number is that person's chat ID. If `"result":[]` is empty, send the bot another message and reload.
5. Add to `.env`:
   ```
   TELEGRAM_BOT_TOKEN=<TOKEN>
   TELEGRAM_CHAT_VAROEK=<Varoek's chat id>
   TELEGRAM_CHAT_PARTNER=<Partner's chat id>
   ```
6. Recreate and test:
   ```
   cd /mnt/wd-ssd/jobradar/repo
   docker compose up -d --force-recreate
   docker compose exec jobradar python -m app test-telegram
   ```
   Expected output: `partner: OK` and `varoek: OK`, and each phone receives
   "Job Radar test message for ...". Partner's arrives silently.
7. Send a real digest now:
   ```
   docker compose exec jobradar python -m app run digest --force
   ```

Behaviour to expect:

- Daily at `schedule.digest_time` (07:00). Per person: top `digest.career_top` (5) career jobs,
  up to `digest.side_top` (3) side gigs, and tracker follow-ups due today or overdue.
  Only jobs scoring at least `digest.min_score` (50) and never sent before.
- Nothing new: no message. Once a week (`schedule.weekly_note_weekday`, 0 = Monday) a short
  "nothing new this week" note is sent instead.
- Partner's privacy, `profiles.partner.discreet` in `config.yaml`:
  `spoiler` (default) = silent notification, first line is only "Your daily update: N new matches",
  titles and companies hidden until tapped; `summary_only` = just that line and a link;
  `off` = normal.
- Employer Group jobs never appear in any digest.
- Operator alerts (a source failing twice in a row, a parser extracting nothing, the AI cap reached)
  go to `digest.alerts_profile` (varoek), once per incident.

**Done when:** `test-telegram` prints `OK` for both and both phones received the test message.

Error `chat not found` or `Forbidden: bot was blocked by the user`: that person has not pressed
Start, or the chat ID is wrong. `Unauthorized`: the token is wrong.

## 9. AI grading: OpenRouter

Skip this part to run on rule scores only; everything else works without it.

1. Create an account at `https://openrouter.ai`, add a small amount of credit (**Credits** page).
2. Open the **Keys** page, **Create Key**, name `jobradar`. Set a **credit limit** on the key
   (e.g. 5 USD) as a second safety net besides the app's own daily cap. Copy the key (`sk-or-v1-...`);
   it is shown once.
3. On `https://openrouter.ai/models` find the DeepSeek chat model you want and copy its exact slug
   and its input / output price per million tokens.
4. In `config.yaml` under `ai:` set `model:` to that slug and `price_in_per_mtok_usd` /
   `price_out_per_mtok_usd` to the listed prices (used only for the cost estimate). Review:
   - `daily_cap_calls: 60` (hard stop per day, retries count)
   - `grade_thin_jobs: false` (title-only email jobs keep their rule score)
   - `provider: {}`; to ask OpenRouter to avoid providers that keep prompts: `provider: {data_collection: deny}`
5. Add to `.env`: `OPENROUTER_API_KEY=<the key>`
6. Recreate and grade:
   ```
   cd /mnt/wd-ssd/jobradar/repo
   docker compose up -d --force-recreate
   docker compose exec jobradar python -m app run grade
   ```
   Expected JSON: `"grade": {"graded": N, "failed": 0, ..., "disabled": false}`.

**Done when:** `graded` is above 0, cards in the inbox show an AI reason line, and the
"AI grading" box on the Sources page shows today's calls against the cap and an estimated cost.

| Symptom | Cause | Fix |
|---|---|---|
| `"disabled": true` | key missing in the container, or `ai.enabled: false` | step 5-6 |
| `"config_error": "HTTP 401: API key rejected"` | wrong key | new key in `.env`, recreate |
| `"config_error": "HTTP 402: ..."` | no credit, or the key's credit limit is used up | add credit / raise the limit |
| `"config_error": "HTTP 404: model not found ..."` | wrong `ai.model` slug | step 3-4, then restart |
| `"capped": true` | daily cap reached | normal; grading resumes next day. Remaining jobs keep their rule score |
| `"skipped_thin"` high | email jobs without a description | expected with `grade_thin_jobs: false` |

A `config_error` stops the run after one call: no job is marked failed, nothing is retried, and the
Sources page and a Telegram alert show the reason. Jobs stay queued and are graded on the next run
after the fix. A job whose answer stayed invalid after the retries is marked `failed`, keeps its rule
score and gets one more attempt on a later day.

What is sent to the model: the job text and the profile summary / CV text with names (`pii.names`),
phone numbers, email addresses, street addresses and `pii.extra_terms` removed. A CV file that still
contains the word `PLACEHOLDER` is not sent at all.

## 10. Adzuna (optional): Australia and Singapore on-site jobs

1. Register at `https://developer.adzuna.com` and create an application. Copy the **Application ID**
   and **Application Key**. Read the terms shown there.
2. Add to `.env`:
   ```
   ADZUNA_APP_ID=<id>
   ADZUNA_APP_KEY=<key>
   ```
3. In `config.yaml` set `sources.adzuna.enabled: true`. Each line under `searches:` is one API call
   per run (13 by default, twice a day). Edit the `what:` terms as needed.
4. Recreate and run only this source:
   ```
   cd /mnt/wd-ssd/jobradar/repo
   docker compose up -d --force-recreate
   docker compose exec jobradar python -m app run feeds --only adzuna
   ```

**Done when:** the JSON shows `adzuna` with `fetched` above 0 and no `error`, and
**Partner - On-site** lists jobs in Perth, Brisbane or Singapore.

## 11. CV texts and the tailoring prompt

1. Replace the placeholder files with plain text or Markdown (no tables):
   ```
   /mnt/wd-ssd/jobradar/config/cv/partner_procurement_contracts.md
   /mnt/wd-ssd/jobradar/config/cv/partner_process_excellence.md
   /mnt/wd-ssd/jobradar/config/cv/varoek_infra_cloud.md
   ```
   Easiest from the Windows PC through the Samba share: `Z:\jobradar\config\cv\`.
   The word `PLACEHOLDER` must not remain in the file.
2. No restart is needed; the files are read when used.
3. In an inbox, click **CV prompt** on a job, choose the CV version, click **Copy prompt**, and
   paste it into a Claude chat yourself. The app sends this prompt nowhere.

To add a CV version: add a line under `profiles.<name>.cv_versions` in `config.yaml`
(`key`, `label`, `file`), create the file, then `docker compose restart jobradar`.

**Done when:** the prompt page shows the real CV text instead of the placeholder notice.

## 12. Backup and restore

- Automatic: every night at `schedule.backup_time` (02:00) to
  `/mnt/wd-ssd/jobradar/data/backups/jobradar-YYYYMMDD-HHMMSS.db`, integrity-checked; files older
  than `backup.retention_days` (14) are deleted.
- Manual backup:
  ```
  cd /mnt/wd-ssd/jobradar/repo && ./scripts/backup.sh
  ```
- Restore (stops the app, keeps the current database as `jobradar.db.before-restore-<stamp>`, starts again):
  ```
  cd /mnt/wd-ssd/jobradar/repo
  ./scripts/restore.sh /mnt/wd-ssd/jobradar/data/backups/<FILE>.db
  ```
- The backups are on the same SSD as the database. Copy `backups/`, `config/` and `repo/.env`
  somewhere else from time to time.

**Done when:** `./scripts/backup.sh` prints a `"file"` path and `ls /mnt/wd-ssd/jobradar/data/backups/`
lists it.

## 13. Day-to-day operations

| Task | Command (from `/mnt/wd-ssd/jobradar/repo`) |
|---|---|
| Logs, live | `docker compose logs -f --tail 100 jobradar` |
| Restart (after editing `config.yaml`) | `docker compose restart jobradar` |
| Recreate (after editing `.env`) | `docker compose up -d --force-recreate` |
| Re-apply rules to stored jobs (after changing keywords, cities, minimums, Employer list) | `docker compose exec jobradar python -m app reevaluate` |
| Stop / start | `docker compose stop jobradar` / `docker compose start jobradar` |
| Update to a new zip | unpack over `repo/` as in Part 4 step 3 (`.env` is not in the zip and is kept), then `docker compose build && docker compose up -d` |
| Check config | `docker compose exec jobradar python -m app check-config` |

A broken `config.yaml` stops the container from starting; `docker compose logs jobradar` names the
bad setting. `docker compose run --rm --no-deps jobradar python -m app check-config` tests it without starting.

## 14. Final acceptance checklist

- [ ] `curl -s http://127.0.0.1:8090/healthz` prints `ok` on the VM; container is `healthy`.
- [ ] Every enabled user logs in at `https://jobradar.datanest.my.id`; each lands on their own inbox.
- [ ] Sources page: feeds OK; "IMAP mailbox" OK (if Part 7 done).
- [ ] Partner's inbox shows no employer-group company; the **Employer Group** page exists and its
      buttons (Can apply, Skip, "Not employer group - move to inbox") work.
- [ ] A job saved from an inbox appears in **Tracker**; moving it to "Applied" sets the applied date.
- [ ] `test-telegram` prints OK twice; Partner's message arrived silently.
- [ ] `run backup` creates a file in `data/backups/`.
- [ ] The app is not reachable from outside the LAN: no router port forward, not in the Cloudflare tunnel,
      and `curl -m 3 http://192.168.1.107:8090` from `PC` fails (the port is bound to 127.0.0.1).
- [ ] `fx.last_reviewed` and `reference_figures.last_reviewed` in `config.yaml` are filled in.

## 15. Switching Partner on later

1. In her own Gmail (personal) and the dedicated Gmail, do Part 7.2 and 7.3 for her: label `partner`
   (Show in IMAP ticked), her filters, the LinkedIn auto-forward from her personal address.
2. She presses **Start** on the bot from her phone; read her chat ID as in Part 8 step 4.
3. `.env`: set `JOBRADAR_PASSWORD_PARTNER=<8+ characters>` and `TELEGRAM_CHAT_PARTNER=<her chat id>`.
4. `config.yaml`: `profiles.partner.enabled: true`; fill in `pii.names` with her names; check her CV files
   under `config/cv/` and the `company_groups.employer` list.
5. Apply:
   ```
   cd /mnt/wd-ssd/jobradar/repo
   docker compose up -d --force-recreate
   docker compose exec jobradar python -m app check-config
   docker compose exec jobradar python -m app reevaluate
   docker compose exec jobradar python -m app test-telegram
   ```

**Done when:** `check-config` prints `profiles on: partner, varoek`, she can log in at
`https://jobradar.datanest.my.id`, her inboxes and the Employer Group page fill after the next feed run,
and `test-telegram` prints `partner: OK`.
