"""Travel Mistake Uploader - uploads a finished video to YouTube with the
YouTube Data API (no browser, any file size, original file bytes untouched).

Usage:
  python yt_upload.py --auth-only
  python yt_upload.py --meta upload.json

upload.json:
{
  "file": "C:\\...\\video.mp4",
  "title": "...", "description": "...", "tags": ["..."],
  "categoryId": "19",                       # Travel & Events
  "publishAt": "2026-12-04T16:00:00Z",      # optional: schedule (UTC); else private
  "madeForKids": false, "syntheticMedia": true,
  "language": "en",
  "playlists": ["Chasing the Sun | The Travel Mistake"],   # names or IDs
  "thumbnail": "C:\\...\\thumb.png",       # optional
  "captions": "C:\\...\\subs.srt",         # optional
  "result": "C:\\...\\upload_result.json"  # optional: where the video ID is written
}
"""
import argparse, json, os, random, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.force-ssl"]
TOKEN = os.path.join(HERE, "token.json")
CHUNK = 32 * 1024 * 1024
RETRY_STATUS = {500, 502, 503, 504}


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    print(line, flush=True)
    with open(os.path.join(HERE, "upload_log.txt"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def client_secret():
    for d in (HERE, os.path.dirname(HERE)):
        for n in os.listdir(d):
            if n.startswith("client_secret") and n.endswith(".json"):
                return os.path.join(d, n)
    sys.exit("client_secret*.json not found next to the uploader")


def service():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    creds = None
    if os.path.exists(TOKEN):
        creds = Credentials.from_authorized_user_file(TOKEN, SCOPES)
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as e:
            log(f"Token refresh failed ({e}); a new sign-in is needed")
            creds = None
    if not creds or not creds.valid:
        if os.environ.get("TTM_NO_BROWSER") == "1":
            log("NEEDS_SIGNIN: run 'Connect YouTube Uploader.bat'")
            sys.exit(3)
        flow = InstalledAppFlow.from_client_secrets_file(client_secret(), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent",
                                      authorization_prompt_message="Opening Google sign-in in your browser...")
    with open(TOKEN, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def resumable(request, what):
    from googleapiclient.errors import HttpError
    response, tries = None, 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                log(f"{what}: {int(status.progress() * 100)}%")
            tries = 0
        except HttpError as e:
            if e.resp.status not in RETRY_STATUS:
                raise
            tries += 1
        except (OSError, ConnectionError) as e:
            tries += 1
            log(f"{what}: network error {e}")
        if tries:
            if tries > 12:
                raise RuntimeError(f"{what}: too many retries")
            wait = min(300, 2 ** tries + random.random())
            log(f"{what}: retry {tries} in {wait:.0f}s")
            time.sleep(wait)
    return response


def playlist_ids(yt, wanted):
    if not wanted:
        return []
    names, req = {}, yt.playlists().list(part="snippet", mine=True, maxResults=50)
    while req is not None:
        res = req.execute()
        for p in res.get("items", []):
            names[p["snippet"]["title"].strip().lower()] = p["id"]
        req = yt.playlists().list_next(req, res)
    out = []
    for w in wanted:
        pid = w if w.startswith("PL") else names.get(w.strip().lower())
        if pid:
            out.append(pid)
        else:
            log(f"Playlist not found: {w}")
    return out


def upload(meta):
    from googleapiclient.http import MediaFileUpload
    yt = service()
    path = meta["file"]
    size = os.path.getsize(path) / 1e6
    log(f"Uploading {os.path.basename(path)} ({size:.0f} MB)")
    status = {"privacyStatus": "private",
              "selfDeclaredMadeForKids": bool(meta.get("madeForKids", False)),
              "containsSyntheticMedia": bool(meta.get("syntheticMedia", True)),
              "embeddable": True}
    if meta.get("publishAt"):
        status["publishAt"] = meta["publishAt"]
    lang = meta.get("language", "en")
    body = {"snippet": {"title": meta["title"], "description": meta.get("description", ""),
                        "tags": meta.get("tags", []), "categoryId": str(meta.get("categoryId", "19")),
                        "defaultLanguage": lang, "defaultAudioLanguage": lang},
            "status": status}
    media = MediaFileUpload(path, mimetype="video/*", chunksize=CHUNK, resumable=True)
    res = resumable(yt.videos().insert(part="snippet,status", body=body,
                                       media_body=media, notifySubscribers=True), "Video")
    vid = res["id"]
    log(f"Uploaded: https://youtu.be/{vid}  status={res.get('status', {}).get('privacyStatus')} "
        f"publishAt={res.get('status', {}).get('publishAt')} upload={res.get('status', {}).get('uploadStatus')}")
    result = {"id": vid, "url": f"https://youtu.be/{vid}", "steps": {}}

    if meta.get("thumbnail") and os.path.exists(meta["thumbnail"]):
        try:
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(meta["thumbnail"])).execute()
            result["steps"]["thumbnail"] = "ok"; log("Thumbnail set")
        except Exception as e:
            result["steps"]["thumbnail"] = str(e); log(f"Thumbnail failed: {e}")

    for pid in playlist_ids(yt, meta.get("playlists", [])):
        try:
            yt.playlistItems().insert(part="snippet", body={"snippet": {
                "playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": vid}}}).execute()
            result["steps"][f"playlist {pid}"] = "ok"; log(f"Added to playlist {pid}")
        except Exception as e:
            result["steps"][f"playlist {pid}"] = str(e); log(f"Playlist failed: {e}")

    if meta.get("captions") and os.path.exists(meta["captions"]):
        try:
            yt.captions().insert(part="snippet", body={"snippet": {
                "videoId": vid, "language": lang, "name": "English", "isDraft": False}},
                media_body=MediaFileUpload(meta["captions"], mimetype="application/octet-stream")).execute()
            result["steps"]["captions"] = "ok"; log("Captions uploaded")
        except Exception as e:
            result["steps"]["captions"] = str(e); log(f"Captions failed: {e}")

    out = meta.get("result") or os.path.join(os.path.dirname(path), "upload_result.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    log(f"Result saved: {out}")
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--auth-only", action="store_true")
    ap.add_argument("--meta")
    a = ap.parse_args()
    if a.auth_only:
        yt = service()
        ch = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
        name = ch[0]["snippet"]["title"] if ch else "(no channel found)"
        log(f"Connected to channel: {name}")
        return
    with open(a.meta, encoding="utf-8-sig") as f:
        upload(json.load(f))


if __name__ == "__main__":
    main()
