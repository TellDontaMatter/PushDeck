#!/usr/bin/env python3
"""
pushdeck.py — PushDeck CLI
Queue, approve, and fire social posts to X, YouTube, Facebook, Instagram, TikTok.

Usage:
  python3 pushdeck.py add <platform> <text> [datetime] [--title TITLE] [--media PATH]
  python3 pushdeck.py list [--platform PLATFORM] [--status STATUS]
  python3 pushdeck.py approve <id>
  python3 pushdeck.py delete <id>
  python3 pushdeck.py run
  python3 pushdeck.py sync
  python3 pushdeck.py auth youtube
"""

import argparse
import json
import os
import sys
import urllib.request
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import relay

CONFIG_FILE = Path("config.json")
QUEUE_FILE = Path("queue.json")
PLATFORMS = {"x", "youtube", "facebook", "instagram", "tiktok"}


# ── Config ────────────────────────────────────────────────────────────────────

def load_config():
    if not CONFIG_FILE.exists():
        print(f"Error: {CONFIG_FILE} not found. Copy config.example.json and fill in your credentials.")
        sys.exit(1)
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))


# ── Queue ─────────────────────────────────────────────────────────────────────

def load_queue():
    if not QUEUE_FILE.exists():
        return []
    return json.loads(QUEUE_FILE.read_text())

def save_queue(queue):
    QUEUE_FILE.write_text(json.dumps(queue, indent=2))

def next_id(queue):
    return max((p["id"] for p in queue), default=0) + 1


# ── GitHub sync ───────────────────────────────────────────────────────────────

def sync_to_github(config):
    gh = config.get("github", {})
    token = gh.get("token")
    repo = gh.get("repo")
    path = gh.get("queue_path", "queue.json")
    if not token or not repo:
        print("GitHub sync skipped: no token/repo in config.")
        return

    # Get current SHA
    api = f"https://api.github.com/repos/{repo}/contents/{path}"
    req = urllib.request.Request(api, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req) as r:
            current = json.loads(r.read())
        sha = current["sha"]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            sha = None
        else:
            raise

    content = __import__("base64").b64encode(
        QUEUE_FILE.read_bytes()
    ).decode()

    payload = json.dumps({
        "message": f"sync queue {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "content": content,
        **({"sha": sha} if sha else {}),
    }).encode()

    put_req = urllib.request.Request(api, data=payload, method="PUT", headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(put_req) as r:
        print(f"Synced queue.json to GitHub ({repo})")


# ── YouTube OAuth ─────────────────────────────────────────────────────────────

def auth_youtube(config):
    cfg = config.get("youtube", {})
    client_id = cfg.get("client_id")
    client_secret = cfg.get("client_secret")
    if not client_id or not client_secret:
        print("Error: Fill youtube.client_id and youtube.client_secret in config.json first.")
        sys.exit(1)

    scope = "https://www.googleapis.com/auth/youtube.upload"
    redirect = "http://localhost:8765/"
    auth_url = (
        "https://accounts.google.com/o/oauth2/auth?"
        + urllib.parse.urlencode({
            "client_id": client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": scope,
            "access_type": "offline",
            "prompt": "consent",
        })
    )
    print(f"\nOpen this URL in your browser:\n\n  {auth_url}\n")
    print("Waiting for the Google redirect on http://localhost:8765/ ...")
    from http.server import BaseHTTPRequestHandler, HTTPServer
    captured = {}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            captured["code"] = (q.get("code") or [""])[0]
            captured["error"] = (q.get("error") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h1>PushDeck: YouTube connected. You can close this tab.</h1>")
        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 8765), Handler)
    server.timeout = 300
    server.handle_request()
    if captured.get("error"):
        print(f"Error: Google returned {captured['error']}")
        sys.exit(1)
    code = captured.get("code", "")
    if not code:
        print("Error: no authorization code received (timed out).")
        sys.exit(1)

    data = urllib.parse.urlencode({
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect,
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token", data=data
    )
    with urllib.request.urlopen(req) as r:
        token_data = json.loads(r.read())

    token_data["obtained_at"] = int(datetime.now(timezone.utc).timestamp())
    token_data["expires_at"] = token_data["obtained_at"] + int(token_data.get("expires_in", 3600))
    token_file = cfg.get("token_file", "youtube_token.json")
    Path(token_file).write_text(json.dumps(token_data, indent=2))
    print(f"YouTube token saved to {token_file}")


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_add(args):
    queue = load_queue()
    if args.platform not in PLATFORMS:
        print(f"Unknown platform: {args.platform}. Choose from: {', '.join(sorted(PLATFORMS))}")
        sys.exit(1)

    scheduled = args.datetime or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    post = {
        "id": next_id(queue),
        "platform": args.platform,
        "text": args.text,
        "scheduled": scheduled,
        "status": "pending",
        "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if args.title:
        post["title"] = args.title
    if args.media:
        post["media"] = args.media

    queue.append(post)
    save_queue(queue)
    print(f"Added #{post['id']} [{args.platform}] scheduled {scheduled}")


def cmd_list(args):
    queue = load_queue()
    rows = [p for p in queue if p["status"] != "sent"]
    if args.platform:
        rows = [p for p in rows if p["platform"] == args.platform]
    if args.status:
        rows = [p for p in rows if p["status"] == args.status]
    if not rows:
        print("Queue empty.")
        return
    print(f"\n{'ID':<4} {'Platform':<12} {'Status':<10} {'Scheduled':<20} Preview")
    print("-" * 80)
    for p in sorted(rows, key=lambda x: x["scheduled"]):
        preview = p.get("text", p.get("title", ""))[:40]
        print(f"{p['id']:<4} {p['platform']:<12} {p['status']:<10} {p['scheduled']:<20} {preview}")
    print()


def cmd_approve(args):
    queue = load_queue()
    for p in queue:
        if p["id"] == args.id:
            p["status"] = "approved"
            save_queue(queue)
            print(f"Approved #{args.id}")
            return
    print(f"Post #{args.id} not found.")


def cmd_delete(args):
    queue = load_queue()
    before = len(queue)
    queue = [p for p in queue if p["id"] != args.id]
    if len(queue) == before:
        print(f"Post #{args.id} not found.")
        return
    save_queue(queue)
    print(f"Deleted #{args.id}")


def cmd_run(args):
    config = load_config()
    queue = load_queue()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    fired = 0
    for post in queue:
        if post["status"] != "approved":
            continue
        if post["scheduled"] > now:
            continue
        print(f"Firing #{post['id']} [{post['platform']}]...", end=" ")
        try:
            result = relay.dispatch(post, config)
            post["status"] = "sent"
            post["sent_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            post["result"] = str(result)
            print("OK")
            fired += 1
        except Exception as e:
            post["status"] = "failed"
            post["error"] = str(e)
            print(f"FAILED: {e}")
    save_queue(queue)
    if fired:
        try:
            sync_to_github(config)
        except Exception as e:
            print(f"GitHub sync failed: {e}")
    print(f"\nFired {fired} post(s).")


def cmd_sync(args):
    config = load_config()
    sync_to_github(config)


def cmd_auth(args):
    config = load_config()
    if args.platform == "youtube":
        auth_youtube(config)
    else:
        print(f"Auth not yet implemented for: {args.platform}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(prog="pushdeck", description="PushDeck — social post scheduler")
    sub = parser.add_subparsers(dest="command")

    p_add = sub.add_parser("add", help="Add a post to the queue")
    p_add.add_argument("platform", choices=sorted(PLATFORMS))
    p_add.add_argument("text")
    p_add.add_argument("datetime", nargs="?", default=None)
    p_add.add_argument("--title", default=None)
    p_add.add_argument("--media", default=None)

    p_list = sub.add_parser("list", help="Show the queue")
    p_list.add_argument("--platform", default=None)
    p_list.add_argument("--status", default=None)

    p_approve = sub.add_parser("approve", help="Approve a post")
    p_approve.add_argument("id", type=int)

    p_delete = sub.add_parser("delete", help="Delete a post")
    p_delete.add_argument("id", type=int)

    sub.add_parser("run", help="Fire all approved due posts")
    sub.add_parser("sync", help="Push queue.json to GitHub")

    p_auth = sub.add_parser("auth", help="Authenticate a platform")
    p_auth.add_argument("platform", choices=["youtube", "facebook", "instagram", "tiktok"])

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return

    dispatch = {
        "add": cmd_add,
        "list": cmd_list,
        "approve": cmd_approve,
        "delete": cmd_delete,
        "run": cmd_run,
        "sync": cmd_sync,
        "auth": cmd_auth,
    }
    dispatch[args.command](args)


if __name__ == "__main__":
    main()
