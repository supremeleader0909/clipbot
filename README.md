# ClipBot

Paste a YouTube link. ClipBot finds the best moments, cuts them into Shorts or regular clips, burns in word-by-word captions, and schedules them on your channel.

**Cost: ‚Çπ0. Space used on your laptop: 0** (only this ~40 KB folder). All the heavy work runs on GitHub's free cloud computers.

```
 Portal (web page)  ‚îÄ‚îÄ‚ñ∫  GitHub Actions (free cloud computer)  ‚îÄ‚îÄ‚ñ∫  YouTube (scheduled uploads)
  paste link              1. download video        (yt-dlp)
                          2. transcribe speech     (Whisper, free, runs in the cloud)
                          3. pick best moments     (Gemini free tier, or built-in scoring)
                          4. cut + captions        (ffmpeg)
                          5. upload + schedule     (YouTube Data API, free quota)
```

---

## Morning setup (about 25 minutes, done once)

You need three free accounts: GitHub, Google Cloud (the same Google account as your channel), and optionally Google AI Studio.

### 1. Put this folder on GitHub (5 min)
1. Sign in at github.com and click **New repository**. Name it `clipbot` and set it to **Public**. Public repos get unlimited free cloud minutes and a free portal page. Your keys stay secret either way.
2. On the new repo page, click **uploading an existing file** and drag in everything inside this `clipbot` folder.
   - The `.github` folder is hidden in Finder. Press **Cmd + Shift + .** to show it. If dragging it doesn't work, click **Add file ‚Üí Create new file**, type the name `.github/workflows/clip.yml`, and paste in the contents of that file.
3. Click **Commit changes**.

### 2. Let ClipBot post to your YouTube (12 min)
1. Go to https://console.cloud.google.com ‚Üí create a project named `clipbot`.
2. Open **APIs & Services ‚Üí Library**, search for **YouTube Data API v3**, and click **Enable**.
3. Open **APIs & Services ‚Üí OAuth consent screen**:
   - User type: on a Google Workspace account, pick **Internal**. That needs no test users and no publishing, and the login never expires, so skip the last two bullets. On a Gmail account, pick **External**. Fill in the app name and your email.
   - Scopes: add `https://www.googleapis.com/auth/youtube.upload`.
   - Test users: add your own Google account.
   - Then click **Publish app ‚Üí In production**. Without this, your login expires every 7 days. You'll see an "unverified app" warning when you sign in. That's expected, because you're the only user.
4. Open **APIs & Services ‚Üí Credentials ‚Üí Create credentials ‚Üí OAuth client ID**:
   - Type: **Web application**
   - Authorized redirect URI: `https://developers.google.com/oauthplayground`
   - Copy the **Client ID** and **Client secret**.
5. Get your permanent login token without installing anything:
   - Open https://developers.google.com/oauthplayground
   - Click the ‚öôÔ∏è gear (top right), tick **Use your own OAuth credentials**, and paste in your Client ID and secret.
   - In the left box, type `https://www.googleapis.com/auth/youtube.upload` ‚Üí **Authorize APIs** ‚Üí choose your channel's account ‚Üí click **Advanced ‚Üí Go to clipbot** ‚Üí **Allow**.
   - Click **Exchange authorization code for tokens** and copy the **Refresh token**.

### 3. Add your keys to GitHub (3 min)
In the repo, open **Settings ‚Üí Secrets and variables ‚Üí Actions ‚Üí New repository secret** and add:

| Secret name | Value | Required? |
|---|---|---|
| `YT_CLIENT_ID` | Client ID from step 2.4 | yes |
| `YT_CLIENT_SECRET` | Client secret from step 2.4 | yes |
| `YT_REFRESH_TOKEN` | Refresh token from step 2.5 | yes |
| `GEMINI_API_KEY` | Free key from https://aistudio.google.com/apikey. AI picks better moments and writes titles and descriptions. | recommended |
| `YT_COOKIES` | Only if a job fails with "Sign in to confirm you're not a bot". See *Troubleshooting*. | optional |

### 4. Turn on the portal (1 min)
Open **Settings ‚Üí Pages**. Under Source, choose **Deploy from a branch**, then **main** and **/docs**, and click **Save**. After about a minute your portal will be at `https://<your-github-name>.github.io/clipbot/`.

(You can also double-click `docs/index.html` on your laptop. It works the same way.)

### 5. Connect the portal (2 min)
1. On GitHub, go to profile picture ‚Üí **Settings ‚Üí Developer settings ‚Üí Personal access tokens ‚Üí Fine-grained tokens ‚Üí Generate new token**.
   - Repository access: **Only select repositories ‚Üí clipbot**
   - Permissions: **Actions ‚Üí Read and write**
   - Copy the token.
2. Open the portal ‚Üí **Settings** ‚Üí enter `your-github-name/clipbot` and the token ‚Üí **Save & test**.

### 6. First run: test safely
Paste a link, set **Publishing** to **Only make clips (no upload)**, and click **Make clips**. When the job finishes, click **Results & clips** to see the chosen moments and download the files. If you like them, run it again with **Schedule on YouTube**.

---

## ‚ö†Ô∏è Read this: one Google rule

Google locks videos uploaded through the API to **private** when they come from a new Cloud project that hasn't been audited yet. Scheduling still works, but the clips won't go public until the project passes Google's **free** YouTube API audit:
https://support.google.com/youtube/contact/yt_api_form
Fill it in on day 1 and describe it as a personal tool that uploads clips of your own videos to your own channel. Approval usually takes a few days to a few weeks.

**Until approval:** use *Only make clips*, download the clips from the job page, and upload them in YouTube Studio. That takes about 1 minute per clip, and all the cutting and captioning is already done for you.

## Limits of the free setup

| Limit | Why | Workaround |
|---|---|---|
| About 6 uploads a day | YouTube gives 10,000 free quota units a day, and each upload costs 1,600 | Spread clips out. Extra clips are still kept for download. |
| Live streams must have ended | You can only clip something that's finished | Run it after the stream ends |
| About 6 hours per job | GitHub's job time limit | Use the "Fastest" caption setting for streams over 4 hours |
| Clips kept for 7 days | Free storage | Download the ones you want |
| Center framing on Shorts | The full frame sits on a blurred background, with no face tracking yet | Roadmap v2 |

## Troubleshooting
- **"Sign in to confirm you're not a bot"**: YouTube sometimes blocks cloud computers. Install the "Get cookies.txt LOCALLY" browser extension (small, no app needed), open youtube.com while signed in, export the cookies, and paste the whole text into the `YT_COOKIES` secret. Use a secondary Google account for this if you can.
- **"invalid_grant"**: The refresh token expired. Make sure the consent screen is set to **In production** (step 2.3), then redo step 2.5.
- **Portal says 404**: Check the repo name (`owner/name`), and make sure the token has *Actions: read and write* on this repo.

---

## Roadmap (your free PM's plan)

**v1: built (this folder)**
- [x] Portal: paste a link, choose number, length, format, and schedule
- [x] Cloud pipeline: download, transcribe, pick moments, cut, captions, upload
- [x] AI moment picking, titles, and descriptions (Gemini free tier), with offline scoring as a fallback
- [x] Animated word-by-word captions in Shorts style
- [x] YouTube-native scheduling (no server has to stay on)
- [x] Dry-run mode and 7-day clip downloads

**v2: next week**
- [ ] Auto-run: check your channel's free RSS feed every hour and clip each new upload or ended stream automatically (one scheduled workflow, still free)
- [ ] Review step: approve or reject each clip in the portal before it's scheduled
- [ ] Upload captions as a proper subtitle track as well, which helps search
- [ ] Face-tracking crop for Shorts (mediapipe, CPU, free)
- [ ] Auto thumbnails from the best frame

**v3: growth**
- [ ] Post the same clips to Instagram Reels (free Graph API, needs a Business account)
- [ ] Hindi/Hinglish caption styling and translated titles
- [ ] Feedback loop: read each clip's views from the YouTube Analytics API and learn what to pick next time
- [ ] Multiple channels
