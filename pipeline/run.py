"""ClipBot pipeline: YouTube link -> clips with burned-in captions -> scheduled uploads.

Runs on a free GitHub Actions runner. All settings arrive as environment variables
(set by .github/workflows/clip.yml), so nothing user-typed is ever pasted into a shell.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

WORK = Path("work")
OUT = Path("out")
YT_DAILY_UPLOAD_LIMIT = 6  # 10,000 free quota units / 1,600 per upload


def env(name, default=""):
    v = os.environ.get(name, "")
    return v.strip() if v and v.strip() else default


def sh(cmd):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True)


def log(msg):
    print(f"[clipbot] {msg}", flush=True)


# ---------------------------------------------------------------- 1. download
def download(url):
    WORK.mkdir(exist_ok=True)
    if re.search(r"(drive|docs)\.google\.com", url):
        import gdown

        log("Downloading from Google Drive...")
        path = gdown.download(url, str(WORK / "drive_video"), quiet=False, fuzzy=True)
        if not path or not Path(path).exists():
            sys.exit("Couldn't download from Google Drive. In Drive, click Share and set it to "
                     "'Anyone with the link', then try again.")
        src = WORK / "source.mp4"
        Path(path).rename(src)
        return src, {"title": "video"}
    base = [
        "yt-dlp", "--no-playlist", "--write-info-json",
        "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format", "mp4",
        "-o", str(WORK / "source.%(ext)s"),
    ]
    has_cookies = Path("cookies.txt").exists() and Path("cookies.txt").stat().st_size > 0
    if has_cookies:
        base += ["--cookies", "cookies.txt"]
    else:
        log("No YouTube login saved; YouTube will probably block this. Add one in the portal (YouTube connection box).")
    ok = False
    for client in ["default", "tv", "mweb", "web_safari", "web_embedded"]:
        extra = [] if client == "default" else ["--extractor-args", f"youtube:player_client={client}"]
        try:
            sh(base + extra + [url])
            ok = True
            break
        except subprocess.CalledProcessError:
            log(f"Download attempt with '{client}' failed, trying the next method...")
    if not ok:
        sys.exit(
            "YouTube blocked the download (it blocks free cloud computers). Fix once: save a YouTube login "
            "in the portal's 'YouTube download access' box (or refresh it if it's old). Or use the Google Drive route: "
            "in YouTube Studio, open the video, click the 3 dots, Download. Upload the file to Google Drive, "
            "Share it as 'Anyone with the link', and paste that Drive link into ClipBot."
        )
    info = json.loads((WORK / "source.info.json").read_text())
    if info.get("is_live"):
        sys.exit("This stream is still live. Run ClipBot again after the stream ends.")
    return WORK / "source.mp4", info


# ---------------------------------------------------------------- 2. transcribe
def transcribe(src, model_name):
    cache = WORK / "words.json"
    if cache.exists():
        return json.loads(cache.read_text())
    audio = WORK / "audio.wav"
    sh(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "16000", audio])
    from faster_whisper import WhisperModel

    log(f"Transcribing with whisper '{model_name}' on CPU (this is the slow part)...")
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, info = model.transcribe(str(audio), word_timestamps=True, vad_filter=True)
    words = []
    for seg in segments:
        for w in seg.words or []:
            t = w.word.strip()
            if t:
                words.append({"s": round(w.start, 2), "e": round(w.end, 2), "w": t})
        if words and len(words) % 2000 < 20:
            log(f"  ...transcribed up to {seg.end/60:.0f} min")
    log(f"Detected language: {info.language}, {len(words)} words")
    cache.write_text(json.dumps(words))
    return words


def to_sentences(words):
    """Group words into sentences (by punctuation or a pause > 1s)."""
    sents, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = w["w"][-1:] in ".?!"
        pause = nxt is not None and nxt["s"] - w["e"] > 1.0
        if end_punct or pause or nxt is None or len(cur) > 40:
            sents.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": " ".join(x["w"] for x in cur), "words": cur})
            cur = []
    return sents


# ---------------------------------------------------------------- 3. pick clips
HOOKS = re.compile(
    r"\b(secret|mistake|never|always|crazy|insane|best|worst|why|how|truth|actually|"
    r"important|biggest|wow|believe|money|story|tip|trick|nobody|everyone|stop|"
    r"problem|finally|first time|let me tell you|here's the thing)\b",
    re.I,
)


def windows(sents, target):
    lo, hi = target * 0.6, target * 1.4
    for i in range(len(sents)):
        j = i
        while j < len(sents) and sents[j]["e"] - sents[i]["s"] < lo:
            j += 1
        if j >= len(sents):
            break
        if sents[j]["e"] - sents[i]["s"] <= hi:
            yield i, j


def score_window(sents, i, j):
    chunk = sents[i:j + 1]
    dur = chunk[-1]["e"] - chunk[0]["s"]
    text = " ".join(s["text"] for s in chunk)
    n_words = sum(len(s["words"]) for s in chunk)
    speech = sum(s["e"] - s["s"] for s in chunk) / max(dur, 1)  # fewer dead-air gaps
    wps = n_words / max(dur, 1)
    hooks = len(HOOKS.findall(text))
    first_hook = 2.0 if HOOKS.search(chunk[0]["text"]) or chunk[0]["text"].endswith("?") else 0
    punch = text.count("!") * 0.5 + text.count("?") * 0.7
    return speech * 3 + min(wps, 3.5) + hooks * 0.6 + first_hook + punch


def pick_heuristic(sents, n, target):
    cands = sorted(((score_window(sents, i, j), i, j) for i, j in windows(sents, target)), reverse=True)
    chosen = []
    for sc, i, j in cands:
        s, e = sents[i]["s"], sents[j]["e"]
        if all(e + 5 < c["start"] or s > c["end"] + 5 for c in chosen):
            first = sents[i]["text"]
            chosen.append({"start": s, "end": e, "title": first[:90], "description": "", "tags": []})
        if len(chosen) >= n:
            break
    return sorted(chosen, key=lambda c: c["start"])


def pick_gemini(sents, n, target, video_title, key):
    lines = "\n".join(f"[{s['s']:.0f}] {s['text']}" for s in sents)
    prompt = f"""You are a viral short-form video editor. Below is a timestamped transcript
(seconds in brackets) of the YouTube video "{video_title}".
Pick the {n} best self-contained moments for standalone clips of about {target} seconds each
(allowed range {int(target*0.6)}-{int(target*1.4)}s). Prefer strong hooks in the first 3 seconds,
complete thoughts, emotion, humor, surprising facts or useful tips. Clips must not overlap.
Write in the same language as the transcript.
Return ONLY a JSON array of objects with keys:
start (number, seconds), end (number, seconds), title (catchy, max 80 chars, no emojis spam),
description (2-3 sentences), tags (array of 5-10 short keywords).

TRANSCRIPT:
{lines}"""
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
    }
    model = env("GEMINI_MODEL", "gemini-2.5-flash")
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    with urllib.request.urlopen(req, timeout=300) as r:
        data = json.loads(r.read())
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    picks = json.loads(text)
    if isinstance(picks, dict):  # e.g. {"clips": [...]}
        picks = next((v for v in picks.values() if isinstance(v, list)), [])
    out = []
    for p in picks:
        s, e = float(p["start"]), float(p["end"])
        # snap to sentence boundaries so we never cut mid-word
        si = min(sents, key=lambda x: abs(x["s"] - s))
        ei = min(sents, key=lambda x: abs(x["e"] - e))
        s, e = si["s"], ei["e"]
        if not (target * 0.4 <= e - s <= target * 2.0):
            continue
        if any(not (e < c["start"] or s > c["end"]) for c in out):
            continue
        out.append({
            "start": s, "end": e,
            "title": str(p.get("title", ""))[:90] or si["text"][:90],
            "description": str(p.get("description", "")),
            "tags": [str(t) for t in p.get("tags", [])][:15],
        })
    return sorted(out[:n], key=lambda c: c["start"])


def pick_clips(sents, n, target, video_title):
    key = env("GEMINI_API_KEY")
    if key:
        try:
            clips = pick_gemini(sents, n, target, video_title, key)
            if clips:
                log(f"Gemini picked {len(clips)} clips")
                return clips
            log("Gemini returned no usable clips; using built-in picker")
        except Exception as ex:  # free tier hiccup, bad JSON, etc.
            log(f"Gemini failed ({ex}); using built-in picker")
    return pick_heuristic(sents, n, target)


# ---------------------------------------------------------------- 4. render
def ass_time(t):
    t = max(t, 0)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def write_ass(path, words, clip_start, clip_end, vertical):
    w, h = (1080, 1920) if vertical else (1920, 1080)
    size, margin = (78, 560) if vertical else (64, 70)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,{size},&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,{margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    clip_words = [x for x in words if x["s"] >= clip_start - 0.05 and x["e"] <= clip_end + 0.3]
    groups, cur = [], []
    for x in clip_words:
        if cur and (len(cur) >= 3 or x["e"] - cur[0]["s"] > 1.4 or x["s"] - cur[-1]["e"] > 0.6):
            groups.append(cur)
            cur = []
        cur.append(x)
    if cur:
        groups.append(cur)
    lines = []
    for gi, g in enumerate(groups):
        g_end = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else g[-1]["e"] + 0.4
        g_end = min(g_end, g[-1]["e"] + 0.6)
        # highlight the word being spoken (yellow), others white
        for wi, x in enumerate(g):
            seg_s = x["s"]
            seg_e = g[wi + 1]["s"] if wi + 1 < len(g) else g_end
            parts = []
            for k, y in enumerate(g):
                t = y["w"].replace("{", "").replace("}", "").replace("\\", "").upper()
                parts.append(r"{\c&H00FFFF&}" + t + r"{\c&HFFFFFF&}" if k == wi else t)
            lines.append(
                f"Dialogue: 0,{ass_time(seg_s - clip_start)},{ass_time(seg_e - clip_start)},Cap,,0,0,0,,{' '.join(parts)}"
            )
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def render(src, clip, idx, words, vertical):
    OUT.mkdir(exist_ok=True)
    pad_s = max(clip["start"] - 0.15, 0)
    dur = clip["end"] - pad_s + 0.5
    ass = WORK / f"clip_{idx:02d}.ass"
    write_ass(ass, words, pad_s, clip["end"], vertical)
    out = OUT / f"clip_{idx:02d}.mp4"
    subs = f"subtitles={ass.as_posix()}"
    if vertical:
        # full frame in the middle, blurred copy filling the 9:16 background
        vf = (
            "[0:v]split[a][b];"
            "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bg];"
            "[b]scale=1080:-2[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,{subs}[v]"
        )
    else:
        vf = f"[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,{subs}[v]"
    sh([
        "ffmpeg", "-y", "-loglevel", "error", "-ss", f"{pad_s:.2f}", "-i", src, "-t", f"{dur:.2f}",
        "-filter_complex", vf, "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out,
    ])
    return out


# ---------------------------------------------------------------- 5. upload
def youtube_client():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def clean_title(t):
    t = re.sub(r"[<>]", "", t).strip() or "Clip"
    return t[:100]


def upload(yt, path, clip, privacy, publish_at):
    from googleapiclient.http import MediaFileUpload

    body = {
        "snippet": {
            "title": clean_title(clip["title"]),
            "description": clip["description"][:4900],
            "tags": clip["tags"],
            "categoryId": env("YT_CATEGORY_ID", "22"),
        },
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    if publish_at:
        body["status"]["publishAt"] = publish_at
    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            log(f"  upload {int(status.progress() * 100)}%")
    return resp["id"]


def schedule_times(n, first, gap_hours):
    now = dt.datetime.now(dt.timezone.utc)
    if first:
        start = dt.datetime.fromisoformat(first.replace("Z", "+00:00"))
        if start.tzinfo is None:  # no offset given -> assume India time
            start = start.replace(tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
        start = start.astimezone(dt.timezone.utc)
    else:
        start = now + dt.timedelta(hours=2)
    if start < now + dt.timedelta(minutes=20):
        start = now + dt.timedelta(minutes=20)
    return [(start + dt.timedelta(hours=gap_hours * i)).strftime("%Y-%m-%dT%H:%M:%S.000Z") for i in range(n)]


# ---------------------------------------------------------------- main
def main():
    url = env("VIDEO_URL")
    if not url:
        sys.exit("VIDEO_URL is empty")
    n = max(1, min(int(env("NUM_CLIPS", "5")), 20))
    target = max(10, min(int(env("CLIP_SECONDS", "45")), 180))
    vertical = env("VIDEO_FORMAT", "vertical") == "vertical"
    mode = env("PUBLISH_MODE", "schedule")  # schedule | private | public | dry-run
    gap = float(env("GAP_HOURS", "24"))

    src, info = download(url)
    title = info.get("title", "video")
    words = transcribe(src, env("WHISPER_MODEL", "base"))
    if not words:
        sys.exit("No speech found in this video, so there is nothing to caption or clip.")
    sents = to_sentences(words)
    clips = pick_clips(sents, n, target, title)
    log(f"Picked {len(clips)} clips")

    results = []
    for i, c in enumerate(clips, 1):
        if vertical and "#shorts" not in c["title"].lower():
            c["title"] = (c["title"][:90] + " #shorts").strip()
        tags_line = " ".join("#" + re.sub(r"\W+", "", t) for t in c["tags"][:5] if re.sub(r"\W+", "", t))
        full = f"\n\nFull video: {url}" if re.search(r"youtube\.com|youtu\.be", url) else ""  # never leak Drive links
        c["description"] = f"{c['description']}{full}\n{tags_line}".strip()
        path = render(src, c, i, words, vertical)
        results.append({**c, "file": path.name, "video_id": None, "publish_at": None, "error": None})
        log(f"Rendered {path.name}: {c['start']:.0f}s-{c['end']:.0f}s  {c['title']}")

    if mode != "dry-run":
        yt = youtube_client()
        times = schedule_times(len(results), env("FIRST_PUBLISH"), gap)
        for r, t in zip(results, times):
            if sum(1 for x in results if x["video_id"]) >= YT_DAILY_UPLOAD_LIMIT:
                r["error"] = "Skipped: free YouTube quota allows about 6 uploads per day. The file is in the run's artifacts."
                continue
            privacy = {"schedule": "private", "private": "private", "public": "public"}[mode]
            publish_at = t if mode == "schedule" else None
            try:
                r["video_id"] = upload(yt, OUT / r["file"], r, privacy, publish_at)
                r["publish_at"] = publish_at
                log(f"Uploaded {r['file']} -> https://youtu.be/{r['video_id']} (publish {publish_at or privacy})")
            except Exception as ex:
                r["error"] = str(ex)[:300]
                log(f"Upload failed for {r['file']}: {ex}")
                if "quota" in str(ex).lower():
                    break

    (OUT / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"## ClipBot: {title}\n\n| # | Time | Title | YouTube | Publishes (UTC) |\n|---|---|---|---|---|\n")
            for i, r in enumerate(results, 1):
                link = f"[open](https://youtu.be/{r['video_id']})" if r["video_id"] else (r["error"] or mode)
                f.write(f"| {i} | {r['start']:.0f}-{r['end']:.0f}s | {r['title']} | {link} | {r['publish_at'] or '-'} |\n")
            f.write("\nThe rendered clips can be downloaded under **Artifacts** below.\n")
    if mode != "dry-run" and results and not any(r["video_id"] for r in results):
        sys.exit("No clip was uploaded. Check the YouTube secrets (see README, step 3).")


if __name__ == "__main__":
    main()
