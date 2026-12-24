"""Shares each brand's new social posts in Slack #social, 30 links a day (times in PKT).

  9 AM   CrushSVG 3 + SigSignature 3      (Instagram, Facebook, LinkedIn)
  10 AM  The Nevon 6                      (Instagram, Facebook, LinkedIn, TikTok, YouTube, X)
  2 PM   The Nevon 6 new posts
  5 PM   The Nevon 6 new posts
  7 PM   CrushSVG 3 + SigSignature 3 new posts

Runs once and exits, so a scheduler (GitHub Actions or Windows Task Scheduler) starts it.
It keeps no local state: Slack itself shows what was already shared, so the cloud copy and
the laptop copy can both run without sending a link twice.

  python links_bot.py --dry-run          show what would be sent, send nothing
  python links_bot.py --probe            test each source, needs no Slack access
  python links_bot.py --alert            also DM the admin if a round is incomplete
  python links_bot.py --skip x           leave out one or more platforms
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

PKT = timezone(timedelta(hours=5))
BASE = Path(__file__).resolve().parent
GRAPH = "https://graph.facebook.com/v23.0/"
USER_AGENT = "Mozilla/5.0 (compatible; NevonLinksBot/1.0)"
HEADER = "Hey <!channel> Please engage with our latest posts:"
LEAD = timedelta(minutes=30)  # a round closes 30 minutes before the brand's next round
# Only posts published on schedule are shared. Scheduled posts go out within a minute of the
# round's start; anything outside these limits is an extra post and is never sent.
EARLY, LATE = timedelta(minutes=2), timedelta(minutes=15)

THREE = ["instagram", "facebook", "linkedin"]
SIX = THREE + ["tiktok", "youtube", "x"]
ROUNDS = [(9, "crushsvg", THREE), (9, "sigsignature", THREE), (10, "thenevon", SIX),
          (14, "thenevon", SIX), (17, "thenevon", SIX),
          (19, "crushsvg", THREE), (19, "sigsignature", THREE)]
LABEL = {"instagram": "Insta", "facebook": "Facebook", "linkedin": "LinkedIn",
         "tiktok": "TikTok", "youtube": "YouTube", "x": "X"}
BRANDS = {
    "crushsvg": {"name": "CrushSVG", "ig": "crushsvg_net",
                 "li": "https://www.linkedin.com/company/crushsvg/", "slug": "crushsvg"},
    "sigsignature": {"name": "SigSignature", "ig": "sigsignature_com",
                     "li": "https://www.linkedin.com/showcase/sig-signature/", "slug": "sig-signature"},
    "thenevon": {"name": "The Nevon", "ig": "the_nevon",
                 "li": "https://www.linkedin.com/company/the-nevon/", "slug": "the-nevon",
                 "tiktok": "thenevon", "yt": "UC3FsYIIuZ8aEgn618MuslTg", "x": "TheNevon"},
}
CACHE = {}
LINES = []


def load_env():
    path = BASE / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def log(text):
    line = f"[{datetime.now(PKT):%Y-%m-%d %H:%M:%S} PKT] {text}"
    print(line, flush=True)
    LINES.append(line)
    if not os.environ.get("GITHUB_ACTIONS") and not os.environ.get("VERCEL"):
        try:
            with open(BASE / "links_bot.log", "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass  # read-only disk in the cloud


def get_json(url, headers=None, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    head = {"User-Agent": USER_AGENT, **(headers or {})}
    if data:
        head["Content-Type"] = "application/json; charset=utf-8"
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=head), timeout=25) as r:
        return json.load(r)


def iso(text):
    return datetime.fromisoformat(re.sub(r"\+0000$|Z$", "+00:00", text)).astimezone(PKT)


# ---------------------------------------------------------------- sources: [(url, published)]
def meta_pages():
    if "pages" not in CACHE:
        fields = "name,access_token,instagram_business_account{username}"
        CACHE["pages"] = get_json(
            GRAPH + "me/accounts?limit=100&fields=" + urllib.parse.quote(fields),
            {"Authorization": "Bearer " + os.environ["META_SYSTEM_USER_TOKEN"]})["data"]
    return CACHE["pages"]


def meta_page(brand):
    for page in meta_pages():
        if (page.get("instagram_business_account") or {}).get("username") == BRANDS[brand]["ig"]:
            return page
    raise RuntimeError("page is not connected to the Meta token")


def from_instagram(brand):
    page = meta_page(brand)
    rows = get_json(GRAPH + page["instagram_business_account"]["id"] + "/media?fields=permalink,timestamp&limit=15",
                    {"Authorization": "Bearer " + page["access_token"]})["data"]
    return [(r["permalink"], iso(r["timestamp"])) for r in rows if r.get("permalink")]


def from_facebook(brand):
    page = meta_page(brand)
    rows = get_json(GRAPH + page["id"] + "/published_posts?fields=permalink_url,created_time&limit=15",
                    {"Authorization": "Bearer " + page["access_token"]})["data"]
    return [(r["permalink_url"], iso(r["created_time"])) for r in rows if r.get("permalink_url")]


def from_linkedin(brand):
    request = urllib.request.Request(BRANDS[brand]["li"], headers={
        "User-Agent": USER_AGENT, "Accept": "text/html", "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(request, timeout=25) as r:
        html = r.read().decode("utf-8", "ignore")
    found = {}
    for url in re.findall(r"https?://www\.linkedin\.com/posts/[^\s\"'<>?&]+", html):
        m = re.search(r"activity-(\d{18,20})", url)
        # Only the brand's own posts; the page also links to posts by other people.
        if m and url.lower().split("/posts/")[1].startswith(BRANDS[brand]["slug"] + "_"):
            found[url] = datetime.fromtimestamp((int(m.group(1)) >> 22) / 1000, PKT)
    if not found:
        raise RuntimeError("page opened but showed no posts (login wall)")
    return list(found.items())


def from_tiktok(brand):
    import yt_dlp
    handle = BRANDS[brand]["tiktok"]
    options = {"extract_flat": True, "playlistend": 8, "quiet": True, "no_warnings": True}
    with yt_dlp.YoutubeDL(options) as ydl:
        entries = list(ydl.extract_info(f"https://www.tiktok.com/@{handle}", download=False).get("entries") or [])
    # The ID holds the upload date, not the publish date, so only the timestamp field is used.
    return [(f"https://www.tiktok.com/@{handle}/video/{e['id']}", datetime.fromtimestamp(e["timestamp"], PKT))
            for e in entries if e.get("timestamp")]


def from_youtube(brand):
    channel = BRANDS[brand]["yt"]
    if not os.environ.get("YOUTUBE_API_KEY"):  # YouTube's own feed needs no key
        with urllib.request.urlopen(f"https://www.youtube.com/feeds/videos.xml?channel_id={channel}", timeout=25) as r:
            feed = r.read().decode("utf-8")
        return [("https://www.youtube.com/shorts/" + v, iso(t)) for v, t in
                re.findall(r"<yt:videoId>([\w-]+)</yt:videoId>.*?<published>([^<]+)</published>", feed, re.S)]
    rows = get_json("https://www.googleapis.com/youtube/v3/playlistItems?part=contentDetails&maxResults=15"
                    f"&playlistId=UU{channel[2:]}&key=" + urllib.parse.quote(os.environ["YOUTUBE_API_KEY"]))["items"]
    return [("https://www.youtube.com/shorts/" + r["contentDetails"]["videoId"],
             iso(r["contentDetails"]["videoPublishedAt"]))
            for r in rows if r["contentDetails"].get("videoPublishedAt")]


def from_x(brand):
    token = os.environ.get("X_AUTH_TOKEN")
    if not token:
        raise RuntimeError("X_AUTH_TOKEN is not set here")
    from playwright.sync_api import sync_playwright
    handle, found = BRANDS[brand]["x"], {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            context.add_cookies([{"name": "auth_token", "value": token, "domain": ".x.com", "path": "/",
                                  "httpOnly": True, "secure": True, "sameSite": "None"}])
            page = context.new_page()
            page.goto(f"https://x.com/{handle}", timeout=40000, wait_until="domcontentloaded")
            page.wait_for_selector("article time", timeout=20000)
            page.wait_for_timeout(2500)
            for link in page.query_selector_all('article a[href*="/status/"]:has(time)'):
                m = re.match(rf"/({handle})/status/(\d+)", link.get_attribute("href") or "", re.I)
                if m:
                    published = datetime.fromtimestamp(((int(m.group(2)) >> 22) + 1288834974657) / 1000, PKT)
                    found[f"https://x.com/{handle}/status/{m.group(2)}"] = published
        finally:
            browser.close()
    return list(found.items())


SOURCES = {"instagram": from_instagram, "facebook": from_facebook, "linkedin": from_linkedin,
           "tiktok": from_tiktok, "youtube": from_youtube, "x": from_x}


def posts(brand, platform):
    key = (brand, platform)
    if key not in CACHE:
        try:
            CACHE[key] = SOURCES[platform](brand)
        except Exception as error:  # never print URLs here: some contain a key
            code = f" {error.code}" if isinstance(error, urllib.error.HTTPError) else ""
            detail = f": {error}" if isinstance(error, RuntimeError) else ""
            log(f"  {brand} {platform}: could not read ({type(error).__name__}{code}{detail})")
            CACHE[key] = None
    return CACHE[key]


# ---------------------------------------------------------------- rounds
def due_rounds(now):
    """Rounds that are open now, as (start, window_from, window_to, brand, platforms)."""
    result = []
    for hour, brand, platforms in ROUNDS:
        start = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        later = [h for h, b, _ in ROUNDS if b == brand and h > hour]
        end = (start.replace(hour=min(later)) - LEAD) if later else start.replace(hour=23, minute=59)
        if start <= now < end:
            result.append((start, start - LEAD, end, brand, platforms))
    return result


def pick(found, start, shared_text):
    """The unshared post published on time for this round, or None."""
    fresh = [(url, when) for url, when in found
             if start - EARLY <= when <= start + LATE and post_id(url) not in shared_text]
    return min(fresh, key=lambda item: abs(item[1] - start))[0] if fresh else None


def post_id(url):
    m = (re.search(r"activity[-:](\d{18,20})", url) or re.search(r"(?:fbid=|/status/|/video/)(\d+)", url)
         or re.search(r"/(?:p|reel|shorts|post|posts|videos)/([A-Za-z0-9_-]+)", url))
    return m.group(1) if m else url


# ---------------------------------------------------------------- Slack
def slack(method, payload=None, query=""):
    data = get_json(f"https://slack.com/api/{method}{query}",
                    {"Authorization": "Bearer " + os.environ["SLACK_BOT_TOKEN"]}, payload)
    if not data.get("ok"):
        raise RuntimeError(f"Slack {method}: {data.get('error')}")
    return data


def channel_messages(channel):
    """Last 7 days of the channel. Raises if Slack cannot be read, so nothing is ever sent blind."""
    oldest, cursor, messages = time.time() - 7 * 86400, "", []
    while True:
        data = slack("conversations.history", query="?" + urllib.parse.urlencode(
            {"channel": channel, "limit": 200, "oldest": f"{oldest:.0f}", "cursor": cursor}))
        messages += data["messages"]
        cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            return messages


def is_done(messages, low, high, title):
    return any(low.timestamp() <= float(m["ts"]) < high.timestamp() and f"*{title}*" in m.get("text", "")
               for m in messages)


def missing(messages, rounds, skip):
    for start, low, high, brand, platforms in rounds:
        for platform in platforms:
            title = f"{BRANDS[brand]['name']} - {LABEL[platform]}"
            if platform not in skip and not is_done(messages, low, high, title):
                yield start, low, high, brand, platform, title


def share(channel, start, blocks):
    """Adds blocks to this round's message, or opens a new message for the round."""
    body = "\n\n\n\n".join(blocks)
    messages = channel_messages(channel)
    bot_user = slack("auth.test")["user_id"]  # a bot can only edit its own messages
    for message in messages:
        if float(message["ts"]) >= start.timestamp() and message.get("user") == bot_user and message.get("text", "").startswith(HEADER):
            round_hours = [r[0] for r in ROUNDS if r[0] <= datetime.fromtimestamp(float(message["ts"]), PKT).hour]
            if round_hours and max(round_hours) == start.hour:
                slack("chat.update", {"channel": channel, "ts": message["ts"], "unfurl_links": False,
                                      "text": message["text"].rstrip() + "\n\n\n\n" + body})
                return "added to the round's message"
    slack("chat.postMessage", {"channel": channel, "text": f"{HEADER}\n\n{body}", "link_names": 1,
                               "unfurl_links": False, "unfurl_media": False})
    return "sent as a new message"


def run(args):
    now, channel = datetime.now(PKT), os.environ.get("SLACK_SOCIAL_CHANNEL_ID", "C0B107Q0553")
    rounds = due_rounds(now)
    messages = channel_messages(channel)
    if not rounds:
        log("No round is open now.")
        notice(["Slack check OK. No round is open now."])
        return
    everything = " ".join(m.get("text", "") for m in messages)
    ready = {}
    for start, low, high, brand, platform, title in missing(messages, rounds, args.skip):
        found = posts(brand, platform)
        url = pick(found, start, everything) if found else None
        if url:
            ready.setdefault(start, []).append((title, url))
        elif found is not None:
            log(f"  {title}: no post published on time for the {start:%I %p} round")
    for start, items in ready.items():
        for title, url in items:
            log(f"  {title}: {url}")
        if args.dry_run:
            continue
        # Read Slack again right before sending, in case the other copy just shared some of these.
        current = " ".join(m.get("text", "") for m in channel_messages(channel))
        blocks = [f"*{t}*\n<{u}|[View {t.rsplit(' - ', 1)[1]} Post]>" for t, u in items if post_id(u) not in current]
        if blocks:
            log(f"{start:%I %p} round: {len(blocks)} link(s) {share(channel, start, blocks)}.")
    if args.dry_run:
        log("Dry run: nothing was sent.")
        return
    left = list(missing(channel_messages(channel), rounds, args.skip))
    summary = f"Slack check OK. Still missing: {', '.join(t for *_, t in left) or 'nothing'}"
    log(summary)
    notice([summary])
    if args.alert and left and os.environ.get("SLACK_ADMIN_USER_ID"):
        lines = "\n".join(f"• {start:%I %p}: {title}" for start, *_, title in left)
        slack("chat.postMessage", {"channel": os.environ["SLACK_ADMIN_USER_ID"],
                                   "text": f"No on-time post found or readable for:\n{lines}"})


def notice(lines):
    """Shows a result on the GitHub run page."""
    if os.environ.get("GITHUB_ACTIONS"):
        print("::notice::" + "%0A".join(lines), flush=True)


def probe(args):
    results = []
    for brand, platforms in (("crushsvg", THREE), ("sigsignature", THREE), ("thenevon", SIX)):
        for platform in platforms:
            if platform in args.skip:
                continue
            found = posts(brand, platform)
            text = f"{brand} {platform}: " + (f"OK, {len(found)} posts, newest {max(w for _, w in found):%d %b %H:%M}"
                                              if found else "FAILED")
            log(text)
            results.append(text)
    notice(results)


def web_check(dry_run, alert):
    """One check for the Vercel agent, used while the GitHub secrets are not set."""
    CACHE.clear()
    LINES.clear()
    status = 200
    try:
        run(argparse.Namespace(dry_run=dry_run, alert=alert, skip=["x"]))
    except Exception as error:
        status = 500
        log(f"Stopped: {type(error).__name__}")
    return status, "\n".join(LINES)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--alert", action="store_true")
    parser.add_argument("--skip", nargs="*", default=[], choices=SIX)
    args = parser.parse_args()
    load_env()
    probe(args) if args.probe else run(args)


if __name__ == "__main__":
    sys.exit(main())
