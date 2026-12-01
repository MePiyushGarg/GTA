# Chaos of GTA 6 — setup guide

## Read this first (honest limits)
- **Permission:** crediting a creator does not license their content. Clip only creators who allow it (get it in writing if you can), or expect takedowns, copyright claims or demonetization on YouTube and Instagram.
- **Untested against live APIs:** the render step was tested on a sample video; everything that talks to YouTube, Instagram, Gemini and R2 needs a first real test run (step 9). Expect small fixes.
- **YouTube API audit:** videos uploaded by an unaudited API project are locked to private. Public/scheduled posting needs Google's API Services audit approved. Until then, publish from YouTube Studio.
- **YouTube quota:** default 10,000 units/day, one upload costs 1,600, so about 6 uploads/day. 5 per day fits, with little room for anything else.
- **Not real time:** GitHub cron runs every 20 min (pipeline) and 10 min (publisher) and can be delayed. "Live" mode means within roughly 20–40 minutes, and "15 minutes before peak" is approximate.
- **No hourly analytics:** the YouTube Analytics API only gives daily data. Peak hours come from `config/settings.json` (`peak_hours_local`, `timezone`); analytics only ranks weekdays once the channel has about 3 weeks of data.
- **Instagram tokens expire** (about 60 days). When they do, you get an alert. Replace the `IG_ACCESS_TOKEN` secret.

## 1. Repo layout
```
.github/workflows/  monitor-and-render.yml, scheduled-publisher.yml   (GitHub requires this exact folder)
agents/             monitor, highlight, editor, seo, scheduler, uploader, logger
utils/              common, storage (R2), google (OAuth)
config/             channels.json (max 10), settings.json
state/              pipeline.json, clips.json, publish.json  (dashboard reads these)
dashboard/index.html
pipeline.py  publisher.py  requirements.txt
```

## 2. Put the files in a PRIVATE GitHub repo
**Easy way (phone friendly):** create the repo, then add three files with "Add file > Create new file":
1. `.github/workflows/bootstrap.yml` (paste the bootstrap file)
2. `.github/workflows/monitor-and-render.yml`
3. `.github/workflows/scheduled-publisher.yml`

Open Actions > "Bootstrap repo" > Run workflow. It adds every other file. Then delete bootstrap.yml.
**Normal way:** upload the zip contents from a computer.

Then: Settings > Actions > General > Workflow permissions > **Read and write**.

## 3. Google / YouTube
1. Google Cloud project: enable **YouTube Data API v3** and **YouTube Analytics API**.
2. OAuth consent screen, then set publishing status to **In production** (Testing tokens expire in 7 days).
3. Create an OAuth client, type **Web application**, redirect URI `https://developers.google.com/oauthplayground`.
4. In OAuth Playground (gear icon: use your own credentials), authorize these scopes, then exchange for tokens:
   `https://www.googleapis.com/auth/youtube.upload`, `.../youtube.readonly`, `.../yt-analytics.readonly`
5. Sign in with the Google account that owns the "Chaos of GTA 6" channel. Copy the **refresh token**.

## 3b. Instagram Reels
Professional (Creator/Business) account linked to a Facebook Page. Create a Meta developer app, use Graph API Explorer to get a token with `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`, exchange it for a long-lived token, and note the Instagram user ID. If calls fail with a version error, change `ig_graph_version` in settings.json.

## 4. Cloudflare R2 (temporary public MP4 links for Instagram)
Create a bucket, enable the public `r2.dev` URL, create an API token with Object Read & Write. The secret is one JSON line:
```
{"endpoint_url":"https://<accountid>.r2.cloudflarestorage.com","access_key_id":"...","secret_access_key":"...","bucket":"your-bucket","public_base_url":"https://pub-xxxx.r2.dev","region":"auto"}
```
Files are deleted after the Reel is published.

## 5. GitHub Secrets (Settings > Secrets and variables > Actions)
| Secret | What |
|---|---|
| `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` | step 3 |
| `IG_USER_ID`, `IG_ACCESS_TOKEN` | step 3b |
| `LLM_API_KEY` | Gemini (default) or OpenAI key; set `llm.provider` and `llm.model` in settings.json |
| `STORAGE_BUCKET_KEYS` | the JSON from step 4 |
| `ALERT_WEBHOOK_URL` (optional) | Discord webhook for failure alerts |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (optional) | Telegram alerts |

`GH_PAT` is **not** a repo secret. The dashboard uses a fine-grained token you paste into the dashboard itself (step 7).

## 6. Add channels
Edit `config/channels.json` or use the dashboard. Max 10. Each entry: name, channel ID (`UC...`), `@handle` or URL, `active`.

## 7. Dashboard
`dashboard/index.html` contains no secrets, so host it anywhere: GitHub Pages in a **public** repo (Pages on private repos needs a paid plan), or just open the file. Create a fine-grained token for this repo only (Contents, Actions, Variables: read and write), then enter `owner/repo` and the token on first load. Stop/Start sets the repo variable `PIPELINE_ENABLED` and the workflows skip when it is `false`.

## 8. Tune
`config/settings.json`: `daily_quota`, `peak_hours_local`, `timezone`, `max_clips_per_run`, scoring `weights`, `whisper_model`.

## 9. First test
Add one active channel that streams GTA 6, then Actions > Monitor and Render > Run workflow. Check the dashboard log. Fix any red step, then let the schedule take over.
