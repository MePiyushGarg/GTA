# Chaos of GTA 6 — setup and use

## 1. Install (works from a phone)
1. In your GitHub repo add three files with exactly these paths and paste the contents of the matching file:
   `.github/workflows/bootstrap.yml`, `.github/workflows/monitor-and-render.yml`, `.github/workflows/scheduled-publisher.yml`
2. Actions > **Bootstrap repo** > Run workflow. It adds every other file. Then delete `bootstrap.yml`.
3. Settings > Actions > General > Workflow permissions > **Read and write** > Save.
4. Settings > Pages > Deploy from a branch > main > / (root). The dashboard is then at `https://<user>.github.io/<repo>/dashboard/`.

## 2. Secrets (Settings > Secrets and variables > Actions)
| Secret | What |
|---|---|
| `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` | Google OAuth (scopes: youtube.upload, youtube.readonly, yt-analytics.readonly) |
| `IG_USER_ID`, `IG_ACCESS_TOKEN` | Instagram Graph API |
| `LLM_API_KEY` | Gemini API key |
| `STORAGE_BUCKET_KEYS` | Cloudflare R2 JSON (endpoint_url, access_key_id, secret_access_key, bucket, public_base_url, region) |
| `YT_COOKIES` | Netscape-format YouTube cookies from a throwaway Google account (lets the server download videos) |
| `ALERT_WEBHOOK_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional failure alerts |

## 3. Two ways to make clips
**Automatic.** Every 20 minutes it checks the creators in `config/channels.json` (max 10), ranks their GTA 6 streams by viewers, takes moments in turns, has Gemini review each one (score 0-10), rejects anything below `min_score`, renders 9:16 clips with captions and a credit, then schedules every clip that passes into hourly slots (peak hours first). There is no daily cap.

**Manual.** Dashboard > Review > paste a YouTube video or live link > Find clips. After 10-25 minutes, watch the previews, tap Select on the ones you like, then Schedule (or tick Post now). Selected clips go to YouTube (scheduled) and Instagram Reels (published at the same time). Nothing is posted without your choice.

## 4. Tuning (`config/settings.json`)
`min_score` (higher = stricter), `timezone` and `peak_hours_local`, `slot_hours_local`, `max_clips_per_run`, `daily_quota` (null = no cap), `manual_candidates`, `manual_min_score`.

## 5. Limits
- YouTube API: default quota is about 6 uploads a day. Extra clips still go to Reels. A higher quota needs Google's API audit. Unaudited projects may keep uploads private.
- GitHub cron can be delayed, so times are approximate.
- Crediting a creator is not a licence. Only clip creators who allow it.
- Cookies expire. If downloads start failing with "Sign in to confirm you're not a bot", export fresh cookies into `YT_COOKIES`.
