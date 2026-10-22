#!/usr/bin/env python3
"""
Autonomous Social Media Harvester & Broadcaster for The Nevon Agent
Eliminates Chrome extension completely.
Fetches new posts for Nadir Bhai, Ali Aun, The Nevon, and CrushSVG across
LinkedIn, Facebook, and Instagram, and broadcasts formatted messages to Slack #social.
"""

import os
import sys
import json
import re
import time
import argparse
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = os.path.join(BASE_DIR, "social_broadcast_history.json")

# Load local .env if present
def load_env_file():
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        if k.strip() not in os.environ:
                            os.environ[k.strip()] = v.strip()
        except Exception:
            pass

load_env_file()

BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
CHANNEL_ID = os.environ.get("SLACK_SOCIAL_CHANNEL_ID", "C0B107Q0553")  # #social
ADMIN_USER_ID = os.environ.get("SLACK_ADMIN_USER_ID", "U0BDPLQ226R")   # Ali Aun

# Pakistan Timezone (PKT = UTC+5)
PKT = timezone(timedelta(hours=5))

LOG_FILE_PATH = os.path.join(BASE_DIR, "social_harvester.log")

def log(msg):
    now_str = datetime.now(PKT).strftime("%Y-%m-%d %H:%M:%S")
    formatted = f"[{now_str} PKT] {msg}"
    if sys.stdout is not None:
        try:
            print(formatted, flush=True)
        except Exception:
            try:
                print(f"[{now_str} PKT] " + str(msg).encode("ascii", "replace").decode("ascii"), flush=True)
            except Exception:
                pass
    try:
        with open(LOG_FILE_PATH, "a", encoding="utf-8") as f:
            f.write(formatted + "\n")
    except Exception:
        pass

# -------------------------------------------------------------
LOCK_FILE = os.path.join(BASE_DIR, ".social_harvester.lock")

def acquire_process_lock():
    if os.path.exists(LOCK_FILE):
        try:
            mtime = os.path.getmtime(LOCK_FILE)
            age_sec = time.time() - mtime
            if age_sec < 240:
                with open(LOCK_FILE, "r") as f:
                    running_pid = f.read().strip()
                log(f"[LOCK ACTIVE] Another harvester instance (PID {running_pid}, active {int(age_sec)}s ago) is already running. Exiting cleanly.")
                return False
        except Exception:
            pass
    try:
        with open(LOCK_FILE, "w") as f:
            f.write(str(os.getpid()))
        return True
    except Exception:
        return True

def release_process_lock():
    try:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
    except Exception:
        pass

def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log(f"Error loading history file: {e}")
    return {"posted_urls": [], "history": [], "completed_slots": {}, "daily_channel_status": {}}

def save_history(history_data):
    try:
        current_disk = {}
        if os.path.exists(HISTORY_FILE):
            try:
                with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                    current_disk = json.load(f)
            except Exception:
                current_disk = {}

        # Merge posted_urls
        merged_urls = list(dict.fromkeys(current_disk.get("posted_urls", []) + history_data.get("posted_urls", [])))
        history_data["posted_urls"] = merged_urls

        # Merge completed_slots
        merged_slots = dict(current_disk.get("completed_slots", {}))
        merged_slots.update(history_data.get("completed_slots", {}))
        history_data["completed_slots"] = merged_slots

        # Merge daily_channel_status
        merged_daily = dict(current_disk.get("daily_channel_status", {}))
        for dt, brands in history_data.get("daily_channel_status", {}).items():
            if dt not in merged_daily:
                merged_daily[dt] = {}
            for b_slot, chans in brands.items():
                if b_slot not in merged_daily[dt]:
                    merged_daily[dt][b_slot] = {}
                merged_daily[dt][b_slot].update(chans)
        history_data["daily_channel_status"] = merged_daily

        # Merge history entries
        existing_hist = current_disk.get("history", [])
        new_hist = history_data.get("history", [])
        seen_keys = set()
        merged_hist = []
        for h in (existing_hist + new_hist):
            k = (h.get("timestamp"), h.get("url"))
            if k not in seen_keys:
                seen_keys.add(k)
                merged_hist.append(h)
        history_data["history"] = merged_hist

        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(history_data, f, indent=2)
    except Exception as e:
        log(f"Error saving history file: {e}")

def is_url_already_posted(url, history_data=None):
    if not history_data:
        history_data = load_history()
    clean = clean_social_url(url)
    
    # Check exact clean URL
    if clean in history_data.get("posted_urls", []):
        return True
    
    # Check normalized ID / permalink
    for posted in history_data.get("posted_urls", []):
        # Match Instagram shortcodes (/p/CODE/)
        m_curr = re.search(r'/(?:p|reel)/([A-Za-z0-9_-]+)', clean)
        m_prev = re.search(r'/(?:p|reel)/([A-Za-z0-9_-]+)', posted)
        if m_curr and m_prev and m_curr.group(1) == m_prev.group(1):
            return True
        # Match FB fbid
        fbid_curr = re.search(r'fbid=(\d+)', clean)
        fbid_prev = re.search(r'fbid=(\d+)', posted)
        if fbid_curr and fbid_prev and fbid_curr.group(1) == fbid_prev.group(1):
            return True
        # Match LinkedIn activity URN
        act_curr = re.search(r'activity[:-](\d+)', clean)
        act_prev = re.search(r'activity[:-](\d+)', posted)
        if act_curr and act_prev and act_curr.group(1) == act_prev.group(1):
            return True

    return False

def record_posted_url(url, brand, platform, history_data=None):
    if not history_data:
        history_data = load_history()
    clean = clean_social_url(url)
    if clean not in history_data.get("posted_urls", []):
        if "posted_urls" not in history_data:
            history_data["posted_urls"] = []
        history_data["posted_urls"].append(clean)
    if "history" not in history_data:
        history_data["history"] = []
    history_data["history"].append({
        "timestamp": datetime.now(PKT).strftime("%Y-%m-%d %H:%M:%S"),
        "brand": brand,
        "platform": platform,
        "url": clean
    })
    save_history(history_data)

# -------------------------------------------------------------
# EXACT REAL-TIME TODAY VALIDATION & GRANULAR CHANNEL REGISTRY
# -------------------------------------------------------------
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"

def is_today_instagram(code):
    """Decodes Instagram Snowflake from shortcode and verifies post was created TODAY in PKT."""
    try:
        mid = 0
        for char in code:
            mid = (mid * 64) + ALPHABET.index(char)
        ts_ms = (mid >> 23) + 1314220021721
        post_dt = datetime.fromtimestamp(ts_ms / 1000, tz=PKT)
        now_dt = datetime.now(PKT)
        is_today = (post_dt.date() == now_dt.date())
        if not is_today:
            log(f"[DateCheck-Instagram] Post '{code}' published on {post_dt.date()} (NOT TODAY). Discarding older post!")
        return is_today
    except Exception as e:
        log(f"[DateCheck-Instagram] Error verifying date for {code}: {e}")
        return False

def is_today_linkedin(url_or_id):
    """Extracts LinkedIn Activity Snowflake URN and verifies post was created TODAY in PKT."""
    try:
        m = re.search(r'(\d{18,20})', str(url_or_id))
        if not m:
            return False
        aid = int(m.group(1))
        ts_ms = aid >> 22
        post_dt = datetime.fromtimestamp(ts_ms / 1000, tz=PKT)
        now_dt = datetime.now(PKT)
        is_today = (post_dt.date() == now_dt.date())
        if not is_today:
            log(f"[DateCheck-LinkedIn] Post ID {aid} published on {post_dt.date()} (NOT TODAY). Discarding older post!")
        return is_today
    except Exception as e:
        log(f"[DateCheck-LinkedIn] Error verifying date for {url_or_id}: {e}")
        return False

def is_channel_already_broadcasted(brand_slot, channel, history_data=None):
    """Checks if this specific channel for this brand has ALREADY been broadcasted today."""
    if not history_data:
        history_data = load_history()
    today = datetime.now(PKT).strftime("%Y-%m-%d")
    daily = history_data.get("daily_channel_status", {}).get(today, {})
    already_url = daily.get(brand_slot, {}).get(channel)
    return bool(already_url)

def mark_channel_broadcasted(brand_slot, channel, url, history_data=None):
    """Records channel broadcast for today in memory and on disk."""
    if not history_data:
        history_data = load_history()
    today = datetime.now(PKT).strftime("%Y-%m-%d")
    if "daily_channel_status" not in history_data:
        history_data["daily_channel_status"] = {}
    if today not in history_data["daily_channel_status"]:
        history_data["daily_channel_status"][today] = {}
    if brand_slot not in history_data["daily_channel_status"][today]:
        history_data["daily_channel_status"][today][brand_slot] = {}
    history_data["daily_channel_status"][today][brand_slot][channel] = url
    record_posted_url(url, brand_slot, channel, history_data)
    save_history(history_data)

def is_recent_facebook_text(text):
    """Strictly verifies that Facebook post text indicates publication today in PKT. Returns False on empty text, login walls, or any older dates."""
    if not text or len(text.strip()) < 15:
        return False
    lower = text.lower()
    
    # Discard login prompts and shallow walls
    if ("see more of" in lower and "log in" in lower) or len(text.strip()) < 40:
        return False

    # Explicit negative checks first (days ago, yesterday, past dates)
    if any(k in lower for k in ["yesterday", "روز", "دن", "days ago"]):
        return False
    if re.search(r'\b(?:\d+\s*d(?:ays?)?|yesterday)\b', lower):
        return False

    # Check for past calendar dates in English and Urdu
    past_dates = [
        "october 14", "oct 14", "october 13", "oct 13", "october 12", "oct 12", "october 11", "oct 11", "october 10", "oct 10",
        "september", "august", "july", "june", "may", "april", "march", "february", "january",
        "اگست", "ستمبر", "جولائی", "جون", "مئی", "اپریل", "مارچ", "فروری", "جنوری"
    ]
    if any(pd in lower for pd in past_dates):
        return False

    # Positive today checks (Minutes, seconds, just now, < 4 hours)
    if any(k in lower for k in ["just now", "ابھی"]):
        return True
    if re.search(r'\b(?:just now|\d+\s*m(?:in(?:ute)?s?)?)\b', lower):
        return True
    # Urdu: must have a digit before منٹ or سیکنڈ to avoid matching 'کمنٹ' (Urdu comment button)
    if re.search(r'\d+\s*(?:منٹ|سیکنڈ)', text):
        return True

    # English hours (< 4 hrs)
    m_h = re.search(r'\b(\d+)\s*h(?:rs?|ours?)?\b', lower)
    if m_h and int(m_h.group(1)) <= 4:
        return True
    # Urdu hours (< 4 hrs)
    m_u = re.search(r'(\d+)\s*گھنٹ', text)
    if m_u and int(m_u.group(1)) <= 4:
        return True

    return False

# -------------------------------------------------------------
# URL CLEANING & FORMATTING (Exact Replica of Nevon Copy)
# -------------------------------------------------------------
def clean_social_url(url):
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        # Drop tracking and messy FB/LinkedIn params
        keys_to_drop = [k for k in qs.keys() if any(k.startswith(p) for p in ["trackingId", "ref", "utm_", "rcm", "__cft", "__tn", "fbclid"])]
        for k in keys_to_drop:
            qs.pop(k, None)
        new_query = urllib.parse.urlencode(qs, doseq=True)
        cleaned = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, ""))
        return cleaned.rstrip("/")
    except Exception:
        return url.strip()

def detect_platform(url):
    lower = url.lower()
    if "facebook.com" in lower or "fb.me" in lower or "fb.watch" in lower:
        return "Facebook"
    if "instagram.com" in lower or "instagr.am" in lower:
        return "Insta"
    if "linkedin.com" in lower or "lnkd.in" in lower:
        return "Linkedin"
    return "Social"

def resolve_brand(url, brand_hint=None):
    if brand_hint and brand_hint != "auto":
        bh = str(brand_hint).lower()
        if "ali" in bh or "personal" in bh:
            return "ali"
        if "nadir" in bh:
            return "nadir"
        if "sigsignature" in bh or "sig" in bh:
            return "sigsignature"
        if "crushsvg" in bh or "crush" in bh:
            return "crushsvg"
        if "thenevon" in bh or "nevon" in bh:
            return "thenevon"
        return bh

    lower = url.lower()
    if "sigsignature" in lower or "sig-signature" in lower or "61595216736684" in lower:
        return "sigsignature"
    if "crushsvg" in lower or "61593405728605" in lower:
        return "crushsvg"
    if "ali-aun" in lower:
        return "ali"
    if "sardar-muhammad-nadir" in lower or "nadir" in lower or "nadir1214" in lower:
        return "nadir"
    if "thenevon" in lower or "the_nevon" in lower or "the-nevon" in lower or "61591527347235" in lower:
        return "thenevon"
    
    # Generic URLs / shortlinks: resolve by current PKT time window
    now = datetime.now(PKT)
    h = now.hour
    m = now.minute

    # 10:00 - 11:30 AM -> Nadir Bhai
    if (h == 10) or (h == 11 and m < 30):
        return "nadir"
    # 11:30 AM - 12:45 PM -> Ali Aun
    if (h == 11 and m >= 30) or (h == 12 and m < 45):
        return "ali"
    # 12:45 PM - 1:45 PM -> The Nevon
    if (h == 12 and m >= 45) or (h == 13 and m < 45):
        return "thenevon"
    # 1:45 PM - 2:45 PM -> SigSignature
    if (h == 13 and m >= 45) or (h == 14 and m < 45):
        return "sigsignature"
    # 2:45 PM - 4:30 PM -> CrushSVG
    if (h == 14 and m >= 45) or (h == 15) or (h == 16 and m < 30):
        return "crushsvg"
    # 4:30 PM - 5:30 PM -> Nadir Bhai (2nd post)
    if (h == 16 and m >= 30) or (h == 17 and m < 30):
        return "nadir"
    # 5:30 PM - 8:00 PM -> Ali Aun (2nd post)
    if (h == 17 and m >= 30) or (h >= 18 and h <= 20):
        return "ali"

    return "thenevon"

def format_single_post(url, brand_hint=None):
    clean = clean_social_url(url)
    if not clean:
        return ""
    brand = resolve_brand(clean, brand_hint)
    platform = detect_platform(clean)

    if brand == "nadir":
        return f"Hey <!channel> ! must like and comment on this the post on Nadir bhai Linkedin Account.\n{clean}"
    
    if brand == "ali":
        return f"Hey <!channel> ! must like and comment on this post.\n{clean}"
    
    if brand == "sigsignature":
        if platform == "Insta":
            return f"Hey <!channel> ! must like the new post on SigSignature Insta Page, y'all should follow the page and like the post and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"
        elif platform == "Facebook":
            return f"Hey <!channel> ! must like the new post on SigSignature Facebook Page, y'all should follow the page and like the post and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"
        else:
            return f"Hey <!channel> ! must like the new post on SigSignature Linkedin Page, and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"

    if brand == "crushsvg":
        if platform == "Insta":
            return f"Hey <!channel> ! must like the new post on CrushSVG Insta Page, y'all should follow the page and like the post and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"
        elif platform == "Facebook":
            return f"Hey <!channel> ! must like the new post on CrushSVG Facebook Page, y'all should follow the page and like the post and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"
        else:
            return f"Hey <!channel> ! must like the new post on CrushSVG Linkedin Page, and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"

    # The Nevon Default
    if platform == "Insta":
        return f"Hey <!channel> ! must like this post on The Nevon instagram page, and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"
    elif platform == "Facebook":
        return f"Hey <!channel> ! must like the new post on The Nevon Facebook Page, y'all should follow the page and like the post and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"
    else:
        return f"Hey <!channel> ! must like the new post on The Nevon Linkedin Page, and today we will be giving red tickets and penalty to anyone who have not been interacting with our recent post and they would have to work overtime.\n{clean}"

def format_batch_posts(urls, brand_hint=None):
    if isinstance(urls, str):
        urls = [urls]
    deduped_urls = []
    seen = set()
    for u in urls:
        clean = u.split('|')[0].strip()
        cleaned = clean_social_url(clean)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            deduped_urls.append(cleaned)
    blocks = []
    for u in deduped_urls:
        b = format_single_post(u, brand_hint)
        if b:
            blocks.append(b)
    return "\n\n".join(blocks)

# -------------------------------------------------------------
# SLACK BROADCASTER (Sends as 'The Nevon Agent')
# -------------------------------------------------------------
def post_to_slack_channel(text, channel_id=CHANNEL_ID):
    if not BOT_TOKEN:
        log("ERROR: SLACK_BOT_TOKEN not configured.")
        return False
    # Ensure all @channel occurrences are converted to <!channel>
    formatted_text = re.sub(r'(?<!<!)@channel', '<!channel>', text)
    url = "https://slack.com/api/chat.postMessage"
    headers = {
        "Authorization": f"Bearer {BOT_TOKEN}",
        "Content-Type": "application/json; charset=utf-8"
    }
    payload = {
        "channel": channel_id,
        "text": formatted_text,
        "link_names": 1
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        with urllib.request.urlopen(req, timeout=10) as res:
            data = json.loads(res.read().decode("utf-8"))
            if data.get("ok"):
                log(f"Successfully posted to Slack channel {channel_id}!")
                return True
            else:
                log(f"Slack API error: {data.get('error')}")
                return False
    except Exception as e:
        log(f"Failed to post to Slack: {e}")
        return False

def notify_admin_dm(brand_name, count=1):
    if not ADMIN_USER_ID or not BOT_TOKEN:
        return
    msg = f"📢 Successfully broadcasted *{brand_name}* ({count} post/s) to *#social*! ✨"
    post_to_slack_channel(msg, channel_id=ADMIN_USER_ID)

# -------------------------------------------------------------
# PLAYWRIGHT AUTONOMOUS HARVESTERS
# -------------------------------------------------------------
def harvest_instagram_profile(handle, brand="auto", history=None):
    """Fetches newest unposted post/reel URL from an Instagram public handle without logging in."""
    if brand == "auto":
        if "sigsignature" in handle:
            brand = "sigsignature"
        elif "crushsvg" in handle:
            brand = "crushsvg"
        else:
            brand = "thenevon"

    if is_channel_already_broadcasted(brand, "instagram", history):
        log(f"[Instagram] @{handle} ka link already broadcast ho chuka hai aaj. Wahan jane ki zaroorat nahi hai!")
        return None

    from playwright.sync_api import sync_playwright
    url = f"https://www.instagram.com/{handle}/"
    log(f"Checking Instagram: {url}...")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            page.goto(url, timeout=25000)
            page.wait_for_timeout(3500)
            links = page.eval_on_selector_all('a', 'elements => elements.map(e => e.href)')
            browser.close()

            post_links = [l for l in links if '/p/' in l or '/reel/' in l]
            unique_links = list(dict.fromkeys(post_links))
            log(f"Found {len(unique_links)} post links on @{handle}")
            if unique_links:
                # Check top candidates (index 0 to 5 to safely bypass multiple pinned posts).
                for l in unique_links[:6]:
                    code_m = re.search(r'/(?:p|reel)/([A-Za-z0-9_-]+)', l)
                    if code_m:
                        code = code_m.group(1)
                        # STRICT CHECK: Must be posted TODAY in PKT!
                        if not is_today_instagram(code):
                            continue
                        if not is_url_already_posted(l, history):
                            log(f"[Instagram] Found TODAY'S fresh post: {l}")
                            return l
            log(f"No fresh post published today on @{handle}.")
            return None
    except Exception as e:
        log(f"Instagram harvest error for @{handle}: {e}")
    return None

def harvest_linkedin_activity(profile_or_company_url, brand_slot="auto", history=None):
    """
    Fetches newest post link from LinkedIn autonomously with ZERO authentication,
    zero credentials, and zero risk of restriction using LinkExpanding engine.
    """
    if brand_slot == "auto":
        if "crushsvg" in profile_or_company_url:
            brand_slot = "crushsvg"
        elif "nadir" in profile_or_company_url:
            brand_slot = "nadir_10am" if datetime.now(PKT).hour < 15 else "nadir_5pm"
        elif "ali" in profile_or_company_url:
            brand_slot = "ali_12pm" if datetime.now(PKT).hour < 15 else "ali_6pm"
        else:
            brand_slot = "thenevon"

    if is_channel_already_broadcasted(brand_slot, "linkedin", history):
        log(f"[LinkedIn] {brand_slot} LinkedIn ka link already broadcast ho chuka hai aaj. Wahan jane ki zaroorat nahi hai!")
        return None

    target_url = re.sub(r'/posts/?$', '/', profile_or_company_url)

    headers = {
        'User-Agent': 'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
    }
    log(f"Checking LinkedIn (Zero-Auth Engine): {target_url}...")
    try:
        req = urllib.request.Request(target_url, headers=headers)
        with urllib.request.urlopen(req, timeout=12) as r:
            html = r.read().decode('utf-8', errors='ignore')
            posts = re.findall(r'https?://www\.linkedin\.com/posts/[^\s"\'<>]+', html)
            unique_posts = list(dict.fromkeys(posts))
            def get_aid(u):
                m = re.search(r'activity-(\d{18,20})', u)
                if m:
                    return int(m.group(1))
                m2 = re.search(r'activity:(\d{18,20})', u)
                if m2:
                    return int(m2.group(1))
                return 0

            # Filter to relevant profile handle if applicable
            author_keyword = ""
            if "nadir" in brand_slot:
                author_keyword = "nadir1214"
            elif "ali" in brand_slot:
                author_keyword = "ali-aun"
            elif "crushsvg" in brand_slot:
                author_keyword = "crushsvg"
            elif "sigsignature" in brand_slot:
                author_keyword = "sig-signature"
            elif "thenevon" in brand_slot:
                author_keyword = "the-nevon"

            candidate_posts = [p for p in unique_posts if (not author_keyword or author_keyword in p.lower())]
            if not candidate_posts:
                candidate_posts = unique_posts

            # Sort strictly newest first via Snowflake ID
            candidate_posts.sort(key=get_aid, reverse=True)

            if candidate_posts:
                for l in candidate_posts:
                    # STRICT CHECK: Must be posted TODAY in PKT!
                    if not is_today_linkedin(l):
                        continue
                    if not is_url_already_posted(l, history):
                        log(f"[LinkedIn] Found TODAY'S fresh post: {l}")
                        return l
                log("Top LinkedIn posts are not from today or already in history.")
                return None
            
            urns = re.findall(r'urn:li:activity:(\d+)', html)
            if urns:
                for u in urns[:2]:
                    urn_link = f"https://www.linkedin.com/feed/update/urn:li:activity:{u}/"
                    if not is_today_linkedin(u):
                        continue
                    if not is_url_already_posted(urn_link, history):
                        log(f"[LinkedIn] Found TODAY'S fresh activity URN: {urn_link}")
                        return urn_link
                log("Top LinkedIn activity URNs are not from today or already in history.")
                return None
    except Exception as e:
        log(f"LinkedIn harvest error ({target_url}): {e}")
    return None

def harvest_facebook_page(page_url, brand="auto", history=None):
    """Fetches newest photo/post link from public Facebook page."""
    if brand == "auto":
        if "61595216736684" in page_url:
            brand = "sigsignature"
        elif "61593405728605" in page_url:
            brand = "crushsvg"
        else:
            brand = "thenevon"

    if is_channel_already_broadcasted(brand, "facebook", history):
        log(f"[Facebook] {brand} Facebook page ka link already broadcast ho chuka hai aaj. Wahan jane ki zaroorat nahi hai!")
        return None

    from playwright.sync_api import sync_playwright
    log(f"Checking Facebook: {page_url}...")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            page.goto(page_url, timeout=25000)
            page.wait_for_timeout(4000)
            links = page.eval_on_selector_all('a', 'elements => elements.map(e => e.href)')

            post_links = [l for l in links if ('/posts/' in l or 'photo/?fbid=' in l) and 'set=pb.' not in l]
            unique_links = list(dict.fromkeys(post_links))
            log(f"Found {len(unique_links)} Facebook post links.")
            if unique_links:
                # Check top candidates (bypass pinned posts)
                for l in unique_links[:4]:
                    if not is_url_already_posted(l, history):
                        try:
                            page.goto(l, timeout=18000)
                            page.wait_for_timeout(2500)
                            b_text = page.evaluate("() => document.body.innerText")
                            if not is_recent_facebook_text(b_text):
                                log(f"[Facebook] Post {l} is from an older date (not published today). Discarding older post!")
                                continue
                        except Exception as e:
                            log(f"[Facebook] Age check note: {e}")
                            continue

                        browser.close()
                        log(f"[Facebook] Found fresh post published today: {l}")
                        return l

            browser.close()
            log("Top Facebook posts already in broadcast history or not from today.")
            return None
    except Exception as e:
        log(f"Facebook harvest error: {e}")
    return None

# -------------------------------------------------------------
# SLOT CONTROLLER & RUNNER
# -------------------------------------------------------------
def get_current_slots():
    now = datetime.now(PKT)
    h = now.hour
    m = now.minute

    # 10:00 AM - 11:45 AM Slot (Nadir Bhai): Covers standard 10 AM or scheduled 11 AM post
    if h == 10 or (h == 11 and m < 45):
        return ["10am_nadir"]
    # 12:00 PM Slot (Ali Aun): Only runs 12:00 - 12:45 PM
    if h == 12 and m < 45:
        return ["12pm_ali"]
    # 1:00 PM Slot (The Nevon): STRICTLY starts at 13:00 (1:00 PM) - 13:45 PM
    if h == 13:
        return ["1pm_thenevon"]
    # 2:00 PM Slot (SigSignature): STRICTLY starts at 14:00 (2:00 PM) - 14:45 PM
    if h == 14:
        return ["2pm_sigsignature"]
    # 3:00 PM Slot (CrushSVG): STRICTLY starts at 15:00 (3:00 PM) - 15:45 PM
    if h == 15:
        return ["3pm_crushsvg"]
    # 5:00 PM Slot (The Nevon All Socials & Nadir Bhai): STRICTLY starts at 17:00 (5:00 PM) - 17:45 PM
    if h == 17:
        return ["5pm_thenevon", "5pm_nadir"]
    # 6:00 PM Slot (Ali Aun): STRICTLY starts at 18:00 (6:00 PM) - 18:45 PM
    if h == 18:
        return ["6pm_ali"]

    return []

def get_current_slot():
    slots = get_current_slots()
    return slots[0] if slots else "idle"

def execute_slot_harvest(slot_name):
    history = load_history()
    today_str = datetime.now(PKT).strftime("%Y-%m-%d")

    SLOT_REQUIREMENTS = {
        "10am_nadir": ("nadir_10am", ["linkedin"]),
        "12pm_ali": ("ali_12pm", ["linkedin"]),
        "1pm_thenevon": ("thenevon", ["instagram", "facebook", "linkedin"]),
        "2pm_sigsignature": ("sigsignature", ["instagram", "facebook", "linkedin"]),
        "3pm_crushsvg": ("crushsvg", ["instagram", "facebook", "linkedin"]),
        "5pm_thenevon": ("thenevon_5pm", ["instagram", "facebook", "linkedin"]),
        "5pm_nadir": ("nadir_5pm", ["linkedin"]),
        "6pm_ali": ("ali_6pm", ["linkedin"]),
    }

    if slot_name not in SLOT_REQUIREMENTS:
        log(f"Unknown slot name: {slot_name}. Skipping.")
        return False

    brand_slot, req_channels = SLOT_REQUIREMENTS[slot_name]

    slot_lock_key = f"{today_str}_{slot_name}"
    if slot_lock_key in history.get("completed_slots", {}):
        log(f"[SLOT COMPLETE] Slot '{slot_name}' ({slot_lock_key}) has already been broadcasted and completed today. Skipping.")
        return True

    # Check if all channels for this slot are already completed today
    pending_channels = [ch for ch in req_channels if not is_channel_already_broadcasted(brand_slot, ch, history)]

    if not pending_channels:
        log(f"[SLOT COMPLETE] Slot '{slot_name}' ke sabhi channels ({', '.join(req_channels)}) aaj already broadcast ho chuke hain. Wahan jane ki zaroorat nahi hai!")
        completed_slots = history.get("completed_slots", {})
        completed_slots[slot_lock_key] = datetime.now(PKT).strftime("%Y-%m-%d %H:%M:%S")
        history["completed_slots"] = completed_slots
        save_history(history)
        return True

    log(f"Executing harvest for slot: {slot_name} | Lock Key: {slot_lock_key} | Pending channels: {pending_channels}")
    new_posts_to_broadcast = []
    brand_label = ""

    if slot_name in ["10am_nadir", "5pm_nadir"]:
        brand_label = "Nadir Bhai"
        nadir_url = "https://www.linkedin.com/in/nadir1214/recent-activity/all/"
        link = harvest_linkedin_activity(nadir_url, brand_slot=brand_slot, history=history)
        if (not link or is_url_already_posted(link, history)) and datetime.now(PKT).minute <= 5:
            log(f"Nadir post not detected at exact :00. Polling up to 5 minutes (:00 to :05)...")
            for attempt in range(5):
                time.sleep(45)
                link = harvest_linkedin_activity(nadir_url, brand_slot=brand_slot, history=history)
                if link and not is_url_already_posted(link, history):
                    log(f"Nadir post detected after scheduling delay! Attempt {attempt+1}")
                    break
        if link and not is_url_already_posted(link, history):
            new_posts_to_broadcast.append((brand_slot, "linkedin", link))

    elif slot_name in ["12pm_ali", "6pm_ali"]:
        brand_label = "Ali Aun"
        ali_url = "https://www.linkedin.com/in/ali-aun/recent-activity/all/"
        link = harvest_linkedin_activity(ali_url, brand_slot=brand_slot, history=history)
        if (not link or is_url_already_posted(link, history)) and datetime.now(PKT).minute <= 5:
            log(f"Ali Aun post not detected at exact :00. Polling up to 5 minutes (:00 to :05)...")
            for attempt in range(5):
                time.sleep(45)
                link = harvest_linkedin_activity(ali_url, brand_slot=brand_slot, history=history)
                if link and not is_url_already_posted(link, history):
                    log(f"Ali Aun post detected after scheduling delay! Attempt {attempt+1}")
                    break
        if link and not is_url_already_posted(link, history):
            new_posts_to_broadcast.append((brand_slot, "linkedin", link))

    elif slot_name in ["1pm_thenevon", "5pm_thenevon"]:
        brand_label = "The Nevon"
        # 1. Instagram
        if "instagram" in pending_channels:
            ig_link = harvest_instagram_profile("the_nevon", brand=brand_slot, history=history)
            if ig_link and not is_url_already_posted(ig_link, history):
                new_posts_to_broadcast.append((brand_slot, "instagram", ig_link))

        # 2. Facebook
        if "facebook" in pending_channels:
            fb_link = harvest_facebook_page("https://www.facebook.com/people/The-Nevon/61591527347235/", brand=brand_slot, history=history)
            if fb_link and not is_url_already_posted(fb_link, history):
                new_posts_to_broadcast.append((brand_slot, "facebook", fb_link))

        # 3. LinkedIn
        if "linkedin" in pending_channels:
            li_url = "https://www.linkedin.com/company/the-nevon/posts/"
            li_link = harvest_linkedin_activity(li_url, brand_slot=brand_slot, history=history)
            if (not li_link or is_url_already_posted(li_link, history)) and new_posts_to_broadcast:
                log("LinkedIn post not detected yet (lagging behind FB/Insta). Polling for up to 4 minutes...")
                for attempt in range(5):
                    time.sleep(45)
                    li_link = harvest_linkedin_activity(li_url, brand_slot=brand_slot, history=history)
                    if li_link and not is_url_already_posted(li_link, history):
                        log(f"LinkedIn post appeared after scheduling delay! Attempt {attempt+1}")
                        break

            if li_link and not is_url_already_posted(li_link, history):
                new_posts_to_broadcast.append((brand_slot, "linkedin", li_link))

    elif slot_name == "2pm_sigsignature":
        brand_label = "SigSignature"
        # 1. Instagram
        if "instagram" in pending_channels:
            ig_link = harvest_instagram_profile("sigsignature_com", brand="sigsignature", history=history)
            if ig_link and not is_url_already_posted(ig_link, history):
                new_posts_to_broadcast.append(("sigsignature", "instagram", ig_link))

        # 2. Facebook
        if "facebook" in pending_channels:
            fb_link = harvest_facebook_page("https://www.facebook.com/profile.php?id=61595216736684", brand="sigsignature", history=history)
            if fb_link and not is_url_already_posted(fb_link, history):
                new_posts_to_broadcast.append(("sigsignature", "facebook", fb_link))

        # 3. LinkedIn
        if "linkedin" in pending_channels:
            li_url = "https://www.linkedin.com/showcase/sig-signature/posts/"
            li_link = harvest_linkedin_activity(li_url, brand_slot="sigsignature", history=history)
            if (not li_link or is_url_already_posted(li_link, history)) and new_posts_to_broadcast:
                log("LinkedIn post not detected yet (lagging behind FB/Insta). Polling for up to 4 minutes...")
                for attempt in range(5):
                    time.sleep(45)
                    li_link = harvest_linkedin_activity(li_url, brand_slot="sigsignature", history=history)
                    if li_link and not is_url_already_posted(li_link, history):
                        log(f"LinkedIn post appeared after scheduling delay! Attempt {attempt+1}")
                        break

            if li_link and not is_url_already_posted(li_link, history):
                new_posts_to_broadcast.append(("sigsignature", "linkedin", li_link))

    elif slot_name == "3pm_crushsvg":
        brand_label = "CrushSVG"
        # 1. Instagram
        if "instagram" in pending_channels:
            ig_link = harvest_instagram_profile("crushsvg_net", brand="crushsvg", history=history)
            if ig_link and not is_url_already_posted(ig_link, history):
                new_posts_to_broadcast.append(("crushsvg", "instagram", ig_link))

        # 2. Facebook
        if "facebook" in pending_channels:
            fb_link = harvest_facebook_page("https://www.facebook.com/people/Crushsvg/61593405728605/", brand="crushsvg", history=history)
            if fb_link and not is_url_already_posted(fb_link, history):
                new_posts_to_broadcast.append(("crushsvg", "facebook", fb_link))

        # 3. LinkedIn
        if "linkedin" in pending_channels:
            li_url = "https://www.linkedin.com/company/crushsvg/posts/"
            li_link = harvest_linkedin_activity(li_url, brand_slot="crushsvg", history=history)
            if (not li_link or is_url_already_posted(li_link, history)) and new_posts_to_broadcast:
                log("LinkedIn post not detected yet (lagging behind FB/Insta). Polling for up to 4 minutes...")
                for attempt in range(5):
                    time.sleep(45)
                    li_link = harvest_linkedin_activity(li_url, brand_slot="crushsvg", history=history)
                    if li_link and not is_url_already_posted(li_link, history):
                        log(f"LinkedIn post appeared after scheduling delay! Attempt {attempt+1}")
                        break

            if li_link and not is_url_already_posted(li_link, history):
                new_posts_to_broadcast.append(("crushsvg", "linkedin", li_link))

    # For multi-channel slots (The Nevon, SigSignature & CrushSVG), ensure ALL required channels are gathered together
    if slot_name in ["1pm_thenevon", "2pm_sigsignature", "3pm_crushsvg", "5pm_thenevon"] and new_posts_to_broadcast:
        found_chans = {item[1] for item in new_posts_to_broadcast}
        still_missing = [ch for ch in pending_channels if ch not in found_chans]
        if still_missing and datetime.now(PKT).minute <= 5:
            log(f"Lagging channels detected for {brand_label}: {still_missing}. Quick 10s check before immediate broadcast...")
            for attempt in range(1):
                time.sleep(10)
                if "instagram" in still_missing:
                    if slot_name == "2pm_sigsignature":
                        ig_handle = "sigsignature_com"
                    elif slot_name == "3pm_crushsvg":
                        ig_handle = "crushsvg_net"
                    else:
                        ig_handle = "the_nevon"
                    ig = harvest_instagram_profile(ig_handle, brand=brand_slot, history=history)
                    if ig and not is_url_already_posted(ig, history):
                        new_posts_to_broadcast.append((brand_slot, "instagram", ig))
                        still_missing.remove("instagram")
                if "facebook" in still_missing:
                    if slot_name == "2pm_sigsignature":
                        fb_page = "https://www.facebook.com/profile.php?id=61595216736684"
                    elif slot_name == "3pm_crushsvg":
                        fb_page = "https://www.facebook.com/people/Crushsvg/61593405728605/"
                    else:
                        fb_page = "https://www.facebook.com/people/The-Nevon/61591527347235/"
                    fb = harvest_facebook_page(fb_page, brand=brand_slot, history=history)
                    if fb and not is_url_already_posted(fb, history):
                        new_posts_to_broadcast.append((brand_slot, "facebook", fb))
                        still_missing.remove("facebook")
                if "linkedin" in still_missing:
                    if slot_name == "2pm_sigsignature":
                        li_page = "https://www.linkedin.com/showcase/sig-signature/posts/"
                    elif slot_name == "3pm_crushsvg":
                        li_page = "https://www.linkedin.com/company/crushsvg/posts/"
                    else:
                        li_page = "https://www.linkedin.com/company/the-nevon/posts/"
                    li = harvest_linkedin_activity(li_page, brand_slot=brand_slot, history=history)
                    if li and not is_url_already_posted(li, history):
                        new_posts_to_broadcast.append((brand_slot, "linkedin", li))
                        still_missing.remove("linkedin")
                if not still_missing:
                    log(f"All lagging channels successfully fetched! All {len(new_posts_to_broadcast)} posts bundled together.")
                    break

    if new_posts_to_broadcast:
        urls_to_send = [item[2] for item in new_posts_to_broadcast]
        log(f"Found {len(urls_to_send)} NEW unposted link(s) for {brand_label}!")
        formatted_message = format_batch_posts(urls_to_send, brand_hint=brand_slot)
        log("Generated Slack message block:\n" + formatted_message)
        
        ok = post_to_slack_channel(formatted_message)
        if ok:
            # Mark each channel as broadcasted now that Slack delivery succeeded
            for b_slot, chan, u in new_posts_to_broadcast:
                mark_channel_broadcasted(b_slot, chan, u, history)

            # Check if ALL required channels for this slot have been successfully broadcasted today
            all_done = all(is_channel_already_broadcasted(brand_slot, ch, history) for ch in req_channels)
            if all_done:
                completed_slots = history.get("completed_slots", {})
                completed_slots[slot_lock_key] = datetime.now(PKT).strftime("%Y-%m-%d %H:%M:%S")
                history["completed_slots"] = completed_slots
                save_history(history)
                log(f"[SLOT COMPLETE] All channels ({', '.join(req_channels)}) for {slot_name} broadcasted and locked!")
            else:
                remaining = [ch for ch in req_channels if not is_channel_already_broadcasted(brand_slot, ch, history)]
                save_history(history)
                log(f"[PARTIAL BROADCAST] Broadcasted {len(new_posts_to_broadcast)} channels. Still waiting for: {remaining}. Keeping slot open for next watchdog run.")

            notify_admin_dm(brand_label, len(urls_to_send))
            return True
        else:
            log("Failed to post message block to Slack. Will retry on next watchdog cycle.")
            return False
    else:
        log(f"No new unposted links detected for {slot_name}. Watchdog will re-poll automatically.")
        return False

# -------------------------------------------------------------
# MAIN CLI
# -------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Autonomous Social Media Broadcaster")
    parser.add_argument("--slot", choices=["auto", "10am_nadir", "12pm_ali", "1pm_thenevon", "2pm_sigsignature", "3pm_crushsvg", "5pm_thenevon", "5pm_nadir", "6pm_ali"], default="auto")
    parser.add_argument("--watch", action="store_true", help="Run in continuous background watchdog loop")
    parser.add_argument("--broadcast", help="Manual broadcast link(s) separated by spaces", nargs="+")
    parser.add_argument("--brand", choices=["auto", "nadir", "ali", "thenevon", "sigsignature", "crushsvg"], default="auto")
    parser.add_argument("--test", choices=["instagram", "history", "format"], help="Run unit test")
    args = parser.parse_args()

    log("=== The Nevon Social Harvester & Broadcaster ===")

    # Manual Broadcast override
    if args.broadcast:
        urls = args.broadcast
        log(f"Manual broadcast requested for {len(urls)} link(s)...")
        formatted = format_batch_posts(urls, args.brand)
        print("\n" + formatted + "\n")
        ok = post_to_slack_channel(formatted)
        if ok:
            history = load_history()
            for u in urls:
                b = resolve_brand(u, args.brand)
                p = detect_platform(u)
                record_posted_url(u, b, p, history)
            notify_admin_dm(args.brand if args.brand != "auto" else "Manual", len(urls))
            log("Manual broadcast complete!")
        return

    # Tests
    if args.test == "format":
        test_urls = [
            "https://lnkd.in/p/dzVB7hd3",
            "https://www.instagram.com/p/DeT0bX5D6i3/?img_index=1",
            "https://www.facebook.com/photo/?fbid=122119391043446857&set=a.122107624713446857",
            "https://www.linkedin.com/posts/crushsvg_googleslides-pitchdeck-activity-7514625957979193345-c1Qm"
        ]
        print("\n--- TEST FORMATTING OUTPUT ---")
        print(format_batch_posts(test_urls))
        print("------------------------------\n")
        return

    if args.test == "instagram":
        print("Testing Instagram for the_nevon...")
        res1 = harvest_instagram_profile("the_nevon")
        print("the_nevon latest post:", res1)
        print("Testing Instagram for crushsvg_net...")
        res2 = harvest_instagram_profile("crushsvg_net")
        print("crushsvg_net latest post:", res2)
        return

    if args.test == "history":
        h = load_history()
        print(f"Total posted URLs tracked: {len(h.get('posted_urls', []))}")
        for item in h.get("history", [])[-5:]:
            print(" ", item)
        return

    # Continuous Watchdog Mode
    if args.watch:
        log("Starting Continuous Watchdog Mode (monitoring every 60s during posting windows)...")
        while True:
            try:
                active_slots = get_current_slots()
                for active_slot in active_slots:
                    execute_slot_harvest(active_slot)
            except Exception as e:
                log(f"Watchdog loop iteration error: {e}")
            time.sleep(60)

    # Slot execution
    slot = args.slot
    if slot == "auto":
        slot = get_current_slot()
        log(f"Auto-detected current slot: {slot}")

    if slot == "idle":
        log("Current time is outside active posting windows. Idle.")
        return

    if not acquire_process_lock():
        return

    try:
        execute_slot_harvest(slot)
    finally:
        release_process_lock()

if __name__ == "__main__":
    main()
