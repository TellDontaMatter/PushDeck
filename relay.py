"""
relay.py — Platform routing engine for PushDeck.
Sends queued posts to X, YouTube, Facebook, Instagram, TikTok.
"""

import json
import urllib.request
import urllib.parse
import hmac
import hashlib
import base64
import time
import uuid
import os


# ── X (Twitter) ──────────────────────────────────────────────────────────────

def _x_auth_header(method, url, params, cfg):
    oauth = {
        "oauth_consumer_key": cfg["api_key"],
        "oauth_nonce": uuid.uuid4().hex,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": cfg["access_token"],
        "oauth_version": "1.0",
    }
    all_params = {**params, **oauth}
    param_str = "&".join(f"{urllib.parse.quote(k,'')}"
                         f"={urllib.parse.quote(str(v),'')}"
                         for k, v in sorted(all_params.items()))
    base = "&".join([method.upper(),
                     urllib.parse.quote(url, ""),
                     urllib.parse.quote(param_str, "")])
    signing_key = (urllib.parse.quote(cfg["api_secret"], "") + "&" +
                   urllib.parse.quote(cfg["access_secret"], ""))
    sig = base64.b64encode(
        hmac.new(signing_key.encode(), base.encode(), hashlib.sha1).digest()
    ).decode()
    oauth["oauth_signature"] = sig
    return "OAuth " + ", ".join(
        f'{k}="{urllib.parse.quote(str(v), "")}"'
        for k, v in sorted(oauth.items())
    )


def post_x(text, cfg):
    url = "https://api.twitter.com/2/tweets"
    body = json.dumps({"text": text}).encode()
    auth = _x_auth_header("POST", url, {}, cfg)
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": auth,
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


# ── YouTube ───────────────────────────────────────────────────────────────────

def _youtube_access_token(cfg):
    """Return a live access token, refreshing and re-saving when expired."""
    token_file = cfg.get("token_file", "youtube_token.json")
    if not os.path.exists(token_file):
        raise RuntimeError(f"YouTube token file not found: {token_file}. "
                           "Run: python3 pushdeck.py auth youtube")
    with open(token_file) as f:
        token_data = json.load(f)
    if token_data.get("expires_at", 0) > time.time() + 60 and token_data.get("access_token"):
        return token_data["access_token"]
    refresh = token_data.get("refresh_token")
    if not refresh:
        raise RuntimeError("YouTube token has no refresh_token. "
                           "Run: python3 pushdeck.py auth youtube")
    data = urllib.parse.urlencode({
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data)
    with urllib.request.urlopen(req) as resp:
        fresh = json.loads(resp.read())
    token_data["access_token"] = fresh["access_token"]
    token_data["expires_at"] = int(time.time()) + int(fresh.get("expires_in", 3600))
    if fresh.get("refresh_token"):
        token_data["refresh_token"] = fresh["refresh_token"]
    with open(token_file, "w") as f:
        json.dump(token_data, f, indent=2)
    return token_data["access_token"]


def post_youtube(video_path, title, description, cfg, privacy="private"):
    """Upload a video to YouTube using stored OAuth token."""
    access_token = _youtube_access_token(cfg)

    # Resumable upload
    meta = json.dumps({
        "snippet": {"title": title, "description": description},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }).encode()

    init_url = ("https://www.googleapis.com/upload/youtube/v3/videos"
                "?uploadType=resumable&part=snippet,status")
    init_req = urllib.request.Request(init_url, data=meta, headers={
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/*",
        "X-Upload-Content-Length": str(os.path.getsize(video_path)),
    })
    with urllib.request.urlopen(init_req) as r:
        upload_url = r.headers["Location"]

    with open(video_path, "rb") as f:
        video_data = f.read()
    upload_req = urllib.request.Request(upload_url, data=video_data, headers={
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "video/*",
    })
    with urllib.request.urlopen(upload_req) as r:
        return json.loads(r.read())


# ── Facebook ──────────────────────────────────────────────────────────────────

def post_facebook(text, cfg, image_url=None):
    page_id = cfg["page_id"]
    token = cfg["access_token"]
    endpoint = f"https://graph.facebook.com/v19.0/{page_id}/feed"
    payload = {"message": text, "access_token": token}
    if image_url:
        payload["link"] = image_url
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(endpoint, data=data)
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


# ── Instagram ─────────────────────────────────────────────────────────────────

def post_instagram(image_url, caption, cfg):
    account_id = cfg["account_id"]
    token = cfg["access_token"]

    # Step 1: create media container
    create_url = f"https://graph.facebook.com/v19.0/{account_id}/media"
    payload = urllib.parse.urlencode({
        "image_url": image_url,
        "caption": caption,
        "access_token": token,
    }).encode()
    req = urllib.request.Request(create_url, data=payload)
    with urllib.request.urlopen(req) as r:
        creation_id = json.loads(r.read())["id"]

    # Step 2: publish
    publish_url = f"https://graph.facebook.com/v19.0/{account_id}/media_publish"
    payload = urllib.parse.urlencode({
        "creation_id": creation_id,
        "access_token": token,
    }).encode()
    req = urllib.request.Request(publish_url, data=payload)
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


# ── TikTok ────────────────────────────────────────────────────────────────────

def post_tiktok(video_path, title, cfg):
    """TikTok Content Posting API — requires approved API access."""
    token = cfg["access_token"]
    # Init upload
    init_url = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
    payload = json.dumps({
        "post_info": {"title": title, "privacy_level": "PUBLIC_TO_EVERYONE"},
        "source_info": {"source": "FILE_UPLOAD",
                        "video_size": os.path.getsize(video_path),
                        "chunk_size": os.path.getsize(video_path),
                        "total_chunk_count": 1},
    }).encode()
    req = urllib.request.Request(init_url, data=payload, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
    })
    with urllib.request.urlopen(req) as r:
        init_data = json.loads(r.read())
    upload_url = init_data["data"]["upload_url"]
    publish_id = init_data["data"]["publish_id"]

    # Upload chunk
    with open(video_path, "rb") as f:
        video_data = f.read()
    chunk_req = urllib.request.Request(upload_url, data=video_data, headers={
        "Content-Range": f"bytes 0-{len(video_data)-1}/{len(video_data)}",
        "Content-Type": "video/mp4",
    })
    urllib.request.urlopen(chunk_req)
    return {"publish_id": publish_id}


# ── Dispatcher ────────────────────────────────────────────────────────────────

def dispatch(post, config):
    platform = post["platform"]
    cfg = config.get(platform, {})
    if not cfg:
        raise ValueError(f"No config for platform: {platform}")

    if platform == "x":
        return post_x(post["text"], cfg)
    elif platform == "youtube":
        return post_youtube(post["media"], post["title"],
                            post.get("text", ""), cfg,
                            post.get("privacy", "private"))
    elif platform == "facebook":
        return post_facebook(post["text"], cfg, post.get("media"))
    elif platform == "instagram":
        return post_instagram(post["media"], post["text"], cfg)
    elif platform == "tiktok":
        return post_tiktok(post["media"], post.get("title", ""), cfg)
    else:
        raise ValueError(f"Unknown platform: {platform}")
