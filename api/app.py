"""
NEXA VIDEO HOST — Complete Bot + Web Admin API (single file)
Vercel Python Serverless + Firebase RTDB + Telegram Webhook
"""
import os, json, time, logging, traceback, hmac, hashlib, base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler

import requests
import firebase_admin
from firebase_admin import credentials, db

# ═══════════════════════════════════════════════════════════════════════════
#  CONFIG  (সব ভ্যালু কোডের ভিতরে)
#  ⚠️  Bot token PUBLIC হয়ে গেছে — এখনই @BotFather → /revoke দিয়ে নতুন নিন
# ═══════════════════════════════════════════════════════════════════════════
BOT_TOKEN      = os.environ.get("BOT_TOKEN", "9032640585:AAFdQie8jPNWAx70DL5Ukt02hBXIYQD8zWk").strip()
BOT_USERNAME   = os.environ.get("BOT_USERNAME", "FX_VIDEO_FX_BOT").strip().lstrip("@")
CHANNEL_ID     = os.environ.get("CHANNEL_ID", "-1003995216795").strip()

FIREBASE_DATABASE_URL = os.environ.get(
    "FIREBASE_DATABASE_URL",
    "https://my-bot-4c7a5-default-rtdb.asia-southeast1.firebasedatabase.app",
).strip()

# Firebase service account — এটা অবশ্যই Vercel env var থেকে আসবে অথবা
# লোকালি serviceAccountKey.json ফাইল থেকে পড়বে (নিরাপত্তার জন্য কোডে নেই)
FIREBASE_SERVICE_ACCOUNT_JSON = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()

# Security
WEBHOOK_SECRET       = os.environ.get("WEBHOOK_SECRET", "nexa_webhook_secret_change_me").strip()
SETUP_SECRET         = os.environ.get("SETUP_SECRET", "nexa_setup_secret_change_me").strip()
ADMIN_UID            = os.environ.get("ADMIN_UID", "").strip()
ADMIN_WEB_PASSWORD   = os.environ.get("ADMIN_WEB_PASSWORD", "admin123").strip()
SESSION_SECRET       = os.environ.get("SESSION_SECRET", "nexa_session_change_me").strip()

TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}" if BOT_TOKEN else ""
SESSION = requests.Session()
SESSION.headers.update({"Connection": "keep-alive"})

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("nexa")

# ═══════════════════════════════════════════════════════════════════════════
#  FIREBASE
# ═══════════════════════════════════════════════════════════════════════════
_fb_ready = False

def _load_sa():
    if FIREBASE_SERVICE_ACCOUNT_JSON:
        try:
            return json.loads(FIREBASE_SERVICE_ACCOUNT_JSON)
        except json.JSONDecodeError:
            logger.error("FIREBASE_SERVICE_ACCOUNT_JSON invalid")
            return None
    for p in ("serviceAccountKey.json",
              os.path.join(os.path.dirname(__file__), "..", "serviceAccountKey.json")):
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.error("local SA read failed: %s", e)
    return None

def init_firebase():
    global _fb_ready
    if _fb_ready:
        return True
    if not FIREBASE_DATABASE_URL:
        return False
    sa = _load_sa()
    if not sa:
        logger.error("Service account missing")
        return False
    try:
        if not firebase_admin._apps:
            firebase_admin.initialize_app(
                credentials.Certificate(sa),
                {"databaseURL": FIREBASE_DATABASE_URL}
            )
        _fb_ready = True
        return True
    except Exception as e:
        logger.error("FB init failed: %s", e)
        return False

# ═══════════════════════════════════════════════════════════════════════════
#  TELEGRAM HELPERS
# ═══════════════════════════════════════════════════════════════════════════
def tg_call(method, payload, timeout=10):
    if not TELEGRAM_API:
        return {"ok": False, "description": "missing token"}
    url = f"{TELEGRAM_API}/{method}"
    for attempt in range(2):
        try:
            r = SESSION.post(url, json=payload, timeout=timeout)
            data = r.json()
            if r.status_code == 429:
                ra = data.get("parameters", {}).get("retry_after", 1)
                if attempt == 0:
                    time.sleep(min(int(ra), 3))
                    continue
            return data
        except requests.RequestException as e:
            logger.warning("TG %s err: %s", method, e)
            if attempt == 0:
                time.sleep(1)
    return {"ok": False}

def send_message(chat_id, text, reply_markup=None, parse_mode="HTML", reply_to=None):
    p = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode,
         "disable_web_page_preview": True}
    if reply_markup: p["reply_markup"] = reply_markup
    if reply_to: p["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    return tg_call("sendMessage", p)

def send_video(chat_id, file_id, caption=None, reply_markup=None):
    p = {"chat_id": chat_id, "video": file_id, "supports_streaming": True}
    if caption: p["caption"] = caption; p["parse_mode"] = "HTML"
    if reply_markup: p["reply_markup"] = reply_markup
    return tg_call("sendVideo", p, timeout=20)

def send_document(chat_id, file_id, caption=None):
    p = {"chat_id": chat_id, "document": file_id}
    if caption: p["caption"] = caption; p["parse_mode"] = "HTML"
    return tg_call("sendDocument", p, timeout=20)

def answer_callback(cid, text=None, alert=False):
    p = {"callback_query_id": cid}
    if text: p["text"] = text; p["show_alert"] = alert
    return tg_call("answerCallbackQuery", p)

def edit_message_text(chat_id, mid, text, reply_markup=None):
    p = {"chat_id": chat_id, "message_id": mid, "text": text, "parse_mode": "HTML"}
    if reply_markup: p["reply_markup"] = reply_markup
    return tg_call("editMessageText", p)

# ═══════════════════════════════════════════════════════════════════════════
#  KEYBOARDS
# ═══════════════════════════════════════════════════════════════════════════
MAIN_MENU = {"inline_keyboard": [
    [{"text": "🎬 Browse Videos", "callback_data": "browse"}],
    [{"text": "👤 My Profile",    "callback_data": "profile"}],
    [{"text": "📊 Statistics",    "callback_data": "stats"}],
    [{"text": "ℹ️ Help",          "callback_data": "help"}],
]}

def admin_menu():
    return {"inline_keyboard": [
        [{"text": "👥 Users", "callback_data": "adm_users"},
         {"text": "🎬 Videos", "callback_data": "adm_videos"}],
        [{"text": "👁 Total Views", "callback_data": "adm_views"}],
        [{"text": "❌ Close", "callback_data": "adm_close"}],
    ]}

# ═══════════════════════════════════════════════════════════════════════════
#  FIREBASE HELPERS
# ═══════════════════════════════════════════════════════════════════════════
def now_ms(): return int(time.time() * 1000)
def esc(s):
    if s is None: return ""
    return str(s).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")

def ensure_user(uid, username=None, first_name=None):
    if not init_firebase(): return
    try:
        ref = db.reference(f"users/{uid}")
        snap = ref.get()
        patch = {"id": uid, "last_seen": now_ms()}
        if username: patch["username"] = username
        if first_name: patch["first_name"] = first_name
        if snap is None:
            patch.update({"registered_at": now_ms(), "views": 0, "videos_opened": 0})
            ref.set(patch)
            db.reference("statistics/total_users").transaction(lambda v: (v or 0) + 1)
        else:
            ref.update(patch)
    except Exception as e:
        logger.error("ensure_user: %s", e)

def is_duplicate_update(update_id):
    if not init_firebase(): return False
    ref = db.reference(f"processed_updates/{update_id}")
    state = {"dup": False}
    def txn(cur):
        if cur is not None:
            state["dup"] = True
            return cur
        return {"ts": now_ms()}
    try:
        ref.transaction(txn)
        return state["dup"]
    except Exception as e:
        logger.error("dup check: %s", e)
        return False

def save_video(video_id, data):
    if not init_firebase(): return False
    try:
        db.reference(f"videos/{video_id}").set(data)
        db.reference("statistics/total_videos").transaction(lambda v: (v or 0) + 1)
        return True
    except Exception as e:
        logger.error("save_video: %s", e)
        return False

def find_video_by_message(channel_id, message_id):
    if not init_firebase(): return None
    try:
        snap = db.reference("videos").order_by_child("channel_message_id").equal_to(message_id).get()
        if not snap: return None
        for vid, val in snap.items():
            if str(val.get("channel_id")) == str(channel_id):
                return vid, val
        return None
    except Exception as e:
        logger.error("find_video: %s", e)
        return None

def get_video(video_id):
    if not init_firebase(): return None
    try: return db.reference(f"videos/{video_id}").get()
    except: return None

def is_admin(uid):
    return bool(ADMIN_UID) and str(uid) == str(ADMIN_UID)

def format_size(b):
    try: b = int(b)
    except: return "0 B"
    for u in ("B","KB","MB","GB"):
        if b < 1024: return f"{b:.1f} {u}"
        b /= 1024
    return f"{b:.1f} TB"

# ═══════════════════════════════════════════════════════════════════════════
#  USER HANDLERS
# ═══════════════════════════════════════════════════════════════════════════
def handle_start(chat_id, uid, payload, username, first_name):
    ensure_user(uid, username, first_name)
    if payload.startswith("vid_"):
        handle_video_open(chat_id, uid, payload[4:])
        return
    text = (f"🎬 <b>Welcome to NEXA VIDEO HOST</b>\n\n"
            f"Hi {esc(first_name or 'there')}! 👋\n\n"
            f"Tap <b>Browse Videos</b> to explore.\n\n"
            f"🆔 Your ID: <code>{uid}</code>")
    send_message(chat_id, text, reply_markup=MAIN_MENU)

def handle_video_open(chat_id, uid, video_id):
    video = get_video(video_id)
    if not video:
        send_message(chat_id, "❌ <b>Video not found</b>\n\nThis link is invalid or removed.",
                     reply_markup=MAIN_MENU)
        return
    cap = video.get("caption") or video.get("file_name") or "Video"
    cap_text = (f"🎬 <b>{esc(cap)}</b>\n\n"
                f"📁 ID: <code>{esc(video_id)}</code>\n"
                f"⏱ Duration: {video.get('duration', 0)}s\n"
                f"📦 Size: {format_size(video.get('file_size', 0))}\n"
                f"👁 Views: {int(video.get('views', 0))}")
    fid = video.get("file_id")
    did = video.get("document_file_id")
    if fid: resp = send_video(chat_id, fid, cap_text, MAIN_MENU)
    elif did: resp = send_document(chat_id, did, cap_text)
    else:
        send_message(chat_id, "❌ File reference missing.", reply_markup=MAIN_MENU)
        return
    if resp.get("ok"):
        try:
            db.reference(f"videos/{video_id}/views").transaction(lambda v: (v or 0) + 1)
            db.reference(f"users/{uid}/views").transaction(lambda v: (v or 0) + 1)
            db.reference("statistics/total_views").transaction(lambda v: (v or 0) + 1)
        except Exception as e:
            logger.error("view bump: %s", e)

def handle_profile(chat_id, uid):
    ensure_user(uid)
    try: u = db.reference(f"users/{uid}").get() or {}
    except: u = {}
    reg = u.get("registered_at")
    reg_s = datetime.fromtimestamp(reg/1000, tz=timezone.utc).strftime("%Y-%m-%d") if reg else "—"
    txt = (f"👤 <b>Your Profile</b>\n\n"
           f"🆔 ID: <code>{uid}</code>\n"
           f"📅 Joined: {reg_s}\n"
           f"👁 Views: {int(u.get('views', 0))}")
    send_message(chat_id, txt, reply_markup=MAIN_MENU)

def handle_stats(chat_id):
    try: s = db.reference("statistics").get() or {}
    except: s = {}
    txt = (f"📊 <b>Statistics</b>\n\n"
           f"👥 Users: {int(s.get('total_users', 0))}\n"
           f"🎬 Videos: {int(s.get('total_videos', 0))}\n"
           f"👁 Views: {int(s.get('total_views', 0))}")
    send_message(chat_id, txt, reply_markup=MAIN_MENU)

def handle_help(chat_id):
    send_message(chat_id,
        "ℹ️ <b>Help</b>\n\nTap <b>Browse Videos</b> to see the channel.",
        reply_markup=MAIN_MENU)

def handle_browse(chat_id):
    txt = "🎬 <b>Browse Videos</b>\n\nAll videos are posted in our channel."
    kb = {"inline_keyboard": []}
    if CHANNEL_ID and not CHANNEL_ID.startswith("-"):
        kb["inline_keyboard"].append([{"text": "📺 Open Channel",
                                       "url": f"https://t.me/{CHANNEL_ID.lstrip('@')}"}])
    kb["inline_keyboard"].append([{"text": "⬅️ Back", "callback_data": "menu"}])
    send_message(chat_id, txt, reply_markup=kb)

# ═══════════════════════════════════════════════════════════════════════════
#  CHANNEL POST
# ═══════════════════════════════════════════════════════════════════════════
def extract_video_info(m):
    if "video" in m:
        v = m["video"]
        return {"file_id": v["file_id"], "document_file_id": None,
                "file_name": v.get("file_name", f"video_{v.get('file_unique_id','x')}.mp4"),
                "file_size": v.get("file_size", 0), "duration": v.get("duration", 0)}
    if "document" in m:
        d = m["document"]
        if not d.get("mime_type", "").startswith("video/"): return None
        return {"file_id": None, "document_file_id": d["file_id"],
                "file_name": d.get("file_name", "video.mp4"),
                "file_size": d.get("file_size", 0), "duration": 0}
    return None

def handle_channel_post(msg):
    chat = msg.get("chat", {})
    if str(chat.get("id")) != str(CHANNEL_ID) and \
       str(chat.get("username", "")).lstrip("@") != CHANNEL_ID.lstrip("@"):
        return
    info = extract_video_info(msg)
    if not info: return
    mid = msg.get("message_id")
    caption = msg.get("caption", "")

    if "edit_date" in msg:
        existing = find_video_by_message(CHANNEL_ID, mid)
        if existing:
            vid, val = existing
            try:
                db.reference(f"videos/{vid}").update({
                    "caption": caption, "edited_at": now_ms(),
                    "file_id": info["file_id"] or val.get("file_id"),
                    "document_file_id": info["document_file_id"] or val.get("document_file_id"),
                })
            except Exception as e:
                logger.error("edit: %s", e)
            return

    video_id = f"{mid}_{int(time.time())}"
    deep_link = f"https://t.me/{BOT_USERNAME}?start=vid_{video_id}"
    record = {
        "id": video_id, "file_id": info["file_id"],
        "document_file_id": info["document_file_id"],
        "caption": caption, "file_name": info["file_name"],
        "file_size": info["file_size"], "duration": info["duration"],
        "channel_id": str(CHANNEL_ID), "channel_message_id": mid,
        "upload_date": now_ms(), "views": 0, "deep_link": deep_link,
    }
    if save_video(video_id, record):
        send_message(chat["id"],
            f"✅ <b>Video hosted!</b>\n\n🔗 <code>{deep_link}</code>\n🆔 <code>{video_id}</code>",
            reply_to=mid)

# ═══════════════════════════════════════════════════════════════════════════
#  ADMIN COMMANDS
# ═══════════════════════════════════════════════════════════════════════════
def admin_command(chat_id, uid, cmd, args):
    if not is_admin(uid):
        send_message(chat_id, "⛔ Unauthorized.")
        return
    if cmd == "/admin":
        send_message(chat_id, "🛠 <b>Admin Panel</b>", reply_markup=admin_menu()); return
    if cmd == "/users":
        n = db.reference("statistics/total_users").get() or 0
        send_message(chat_id, f"👥 Users: <b>{int(n)}</b>"); return
    if cmd == "/videos":
        n = db.reference("statistics/total_videos").get() or 0
        send_message(chat_id, f"🎬 Videos: <b>{int(n)}</b>"); return
    if cmd == "/views":
        n = db.reference("statistics/total_views").get() or 0
        send_message(chat_id, f"👁 Views: <b>{int(n)}</b>"); return
    if cmd == "/find":
        if not args: send_message(chat_id, "Usage: /find <video_id>"); return
        v = get_video(args[0])
        if not v: send_message(chat_id, "❌ Not found."); return
        send_message(chat_id,
            f"🎬 <b>Video</b>\nID: <code>{esc(args[0])}</code>\n"
            f"Name: {esc(v.get('file_name'))}\nViews: {v.get('views',0)}\n"
            f"Link: {esc(v.get('deep_link'))}")
        return
    if cmd == "/del":
        if not args: send_message(chat_id, "Usage: /del <video_id>"); return
        vid = args[0]
        if not db.reference(f"videos/{vid}").get():
            send_message(chat_id, "❌ Not found."); return
        db.reference(f"videos/{vid}").delete()
        db.reference("statistics/total_videos").transaction(lambda v: max((v or 1) - 1, 0))
        send_message(chat_id, f"🗑 Deleted <code>{esc(vid)}</code>"); return
    if cmd == "/broadcast":
        txt = " ".join(args).strip()
        if not txt: send_message(chat_id, "Usage: /broadcast <msg>"); return
        users = db.reference("users").get() or {}
        sent = failed = 0
        for u in users.keys():
            if send_message(int(u), txt).get("ok"): sent += 1
            else: failed += 1
        send_message(chat_id, f"📣 Broadcast done.\n✅ {sent}\n❌ {failed}")

# ═══════════════════════════════════════════════════════════════════════════
#  UPDATE ROUTER
# ═══════════════════════════════════════════════════════════════════════════
def process_update(update):
    if not init_firebase():
        return
    uid_update = update.get("update_id")
    if uid_update is not None and is_duplicate_update(uid_update):
        return

    if "channel_post" in update: handle_channel_post(update["channel_post"]); return
    if "edited_channel_post" in update: handle_channel_post(update["edited_channel_post"]); return

    if "callback_query" in update:
        cq = update["callback_query"]
        uid = cq["from"]["id"]; cid = cq["message"]["chat"]["id"]
        data = cq.get("data", "")
        answer_callback(cq["id"])
        ensure_user(uid, cq["from"].get("username"), cq["from"].get("first_name"))
        if data == "menu":
            edit_message_text(cid, cq["message"]["message_id"], "🎬 <b>Main Menu</b>", MAIN_MENU)
        elif data == "browse": handle_browse(cid)
        elif data == "profile": handle_profile(cid, uid)
        elif data == "stats": handle_stats(cid)
        elif data == "help": handle_help(cid)
        elif data == "adm_users" and is_admin(uid):
            n = db.reference("statistics/total_users").get() or 0
            send_message(cid, f"👥 Users: <b>{int(n)}</b>", reply_markup=admin_menu())
        elif data == "adm_videos" and is_admin(uid):
            n = db.reference("statistics/total_videos").get() or 0
            send_message(cid, f"🎬 Videos: <b>{int(n)}</b>", reply_markup=admin_menu())
        elif data == "adm_views" and is_admin(uid):
            n = db.reference("statistics/total_views").get() or 0
            send_message(cid, f"👁 Views: <b>{int(n)}</b>", reply_markup=admin_menu())
        elif data == "adm_close":
            edit_message_text(cid, cq["message"]["message_id"], "Closed.")
        return

    msg = update.get("message")
    if not msg: return
    cid = msg["chat"]["id"]; uid = msg["from"]["id"]
    username = msg["from"].get("username")
    first_name = msg["from"].get("first_name", "")
    text = msg.get("text", "")
    if not text.startswith("/"): return
    parts = text.split()
    cmd = parts[0].split("@")[0].lower()
    args = parts[1:]
    if cmd == "/start":
        handle_start(cid, uid, args[0] if args else "", username, first_name)
        return
    ensure_user(uid, username, first_name)
    if cmd in ("/admin","/users","/videos","/views","/find","/del","/broadcast"):
        admin_command(cid, uid, cmd, args); return
    if cmd == "/profile": handle_profile(cid, uid)
    elif cmd == "/stats": handle_stats(cid)
    elif cmd == "/help": handle_help(cid)

# ═══════════════════════════════════════════════════════════════════════════
#  WEB ADMIN API
# ═══════════════════════════════════════════════════════════════════════════
def _sign(msg): return hmac.new(SESSION_SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()

def issue_token(uid, ttl=86400):
    exp = int(time.time()) + ttl
    raw = f"{uid}:{exp}"
    return base64.urlsafe_b64encode(raw.encode()).decode() + "." + _sign(raw)

def verify_token(tok):
    try:
        b64, sig = tok.split(".")
        raw = base64.urlsafe_b64decode(b64.encode()).decode()
        uid, exp = raw.split(":")
        if not hmac.compare_digest(sig, _sign(raw)): return None
        if int(exp) < int(time.time()): return None
        if not is_admin(uid): return None
        return uid
    except: return None

def admin_login(body):
    pw = body.get("password", "")
    if not ADMIN_WEB_PASSWORD or not hmac.compare_digest(pw, ADMIN_WEB_PASSWORD):
        return 401, {"ok": False, "error": "invalid password"}
    if not ADMIN_UID:
        return 500, {"ok": False, "error": "ADMIN_UID not set"}
    return 200, {"ok": True, "token": issue_token(ADMIN_UID)}

def admin_stats():
    try:
        s = db.reference("statistics").get() or {}
        return 200, {"ok": True, "stats": {
            "users":  int(s.get("total_users", 0)),
            "videos": int(s.get("total_videos", 0)),
            "views":  int(s.get("total_views", 0)),
        }}
    except Exception as e:
        return 500, {"ok": False, "error": str(e)}

def admin_users():
    try:
        users = db.reference("users").get() or {}
        out = [{"id": uid, "username": u.get("username",""),
                "first_name": u.get("first_name",""),
                "views": int(u.get("views",0)),
                "registered_at": u.get("registered_at",0),
                "last_seen": u.get("last_seen",0)} for uid, u in users.items()]
        out.sort(key=lambda x: x.get("last_seen",0), reverse=True)
        return 200, {"ok": True, "users": out}
    except Exception as e:
        return 500, {"ok": False, "error": str(e)}

def admin_videos():
    try:
        vids = db.reference("videos").get() or {}
        out = [{"id": vid, "file_name": v.get("file_name",""),
                "caption": v.get("caption",""),
                "views": int(v.get("views",0)),
                "duration": v.get("duration",0),
                "file_size": v.get("file_size",0),
                "upload_date": v.get("upload_date",0),
                "deep_link": v.get("deep_link","")} for vid, v in vids.items()]
        out.sort(key=lambda x: x.get("upload_date",0), reverse=True)
        return 200, {"ok": True, "videos": out}
    except Exception as e:
        return 500, {"ok": False, "error": str(e)}

def admin_delete_video(body):
    vid = body.get("id","").strip()
    if not vid: return 400, {"ok": False, "error": "missing id"}
    try:
        if not db.reference(f"videos/{vid}").get():
            return 404, {"ok": False, "error": "not found"}
        db.reference(f"videos/{vid}").delete()
        db.reference("statistics/total_videos").transaction(lambda v: max((v or 1) - 1, 0))
        return 200, {"ok": True}
    except Exception as e:
        return 500, {"ok": False, "error": str(e)}

def admin_broadcast(body):
    msg = body.get("message","").strip()
    if not msg: return 400, {"ok": False, "error": "empty"}
    try:
        users = db.reference("users").get() or {}
    except Exception as e:
        return 500, {"ok": False, "error": str(e)}
    sent = failed = 0
    for uid in users.keys():
        r = tg_call("sendMessage", {"chat_id": int(uid), "text": msg, "parse_mode": "HTML"})
        if r.get("ok"): sent += 1
        else: failed += 1
    return 200, {"ok": True, "sent": sent, "failed": failed, "total": len(users)}

# ═══════════════════════════════════════════════════════════════════════════
#  WEBHOOK SETUP
# ═══════════════════════════════════════════════════════════════════════════
def setup_webhook(secret, base_url):
    if not SETUP_SECRET or secret != SETUP_SECRET:
        return {"ok": False, "description": "unauthorized"}
    if not base_url.startswith("https://"):
        return {"ok": False, "description": "invalid url"}
    return tg_call("setWebhook", {
        "url": f"{base_url.rstrip('/')}/api/app",
        "secret_token": WEBHOOK_SECRET,
        "allowed_updates": ["message","callback_query","channel_post","edited_channel_post"],
    })

# ═══════════════════════════════════════════════════════════════════════════
#  VERCEL HTTP HANDLER
# ═══════════════════════════════════════════════════════════════════════════
class handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *a): pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def _auth(self):
        hdr = self.headers.get("Authorization", "")
        if not hdr.startswith("Bearer "): return False
        return verify_token(hdr[7:]) is not None

    def _read_json(self):
        length = int(self.headers.get("Content-Length","0"))
        raw = self.rfile.read(length) if length else b"{}"
        try: return json.loads(raw or b"{}")
        except: return {}

    def do_GET(self):
        try:
            path = self.path.split("?")[0]
            # Health check
            if path in ("/api/app", "/"):
                self._send(200, {"ok": True, "service": "nexa-video-host",
                                 "bot": BOT_USERNAME, "firebase": init_firebase()})
                return
            # Admin GET endpoints
            if not init_firebase():
                self._send(500, {"ok": False, "error": "firebase init failed"}); return
            if not self._auth():
                self._send(401, {"ok": False, "error": "unauthorized"}); return
            if path == "/api/admin/stats":     self._send(*admin_stats())
            elif path == "/api/admin/users":   self._send(*admin_users())
            elif path == "/api/admin/videos":  self._send(*admin_videos())
            else: self._send(404, {"ok": False})
        except Exception:
            logger.error(traceback.format_exc())
            self._send(500, {"ok": False})

    def do_POST(self):
        try:
            path = self.path.split("?")[0]
            body = self._read_json()

            # Webhook setup (protected)
            if path == "/api/setup":
                result = setup_webhook(body.get("secret",""), body.get("url",""))
                self._send(200 if result.get("ok") else 403, result); return

            # Admin login
            if path == "/api/admin/login":
                if not init_firebase():
                    self._send(500, {"ok": False, "error": "firebase init failed"}); return
                self._send(*admin_login(body)); return

            # Admin POST endpoints
            if path.startswith("/api/admin/"):
                if not init_firebase():
                    self._send(500, {"ok": False, "error": "firebase init failed"}); return
                if not self._auth():
                    self._send(401, {"ok": False, "error": "unauthorized"}); return
                if path == "/api/admin/delete_video": self._send(*admin_delete_video(body))
                elif path == "/api/admin/broadcast":  self._send(*admin_broadcast(body))
                else: self._send(404, {"ok": False})
                return

            # Telegram webhook
            if not WEBHOOK_SECRET:
                self._send(500, {"ok": False}); return
            if self.headers.get("X-Telegram-Bot-Api-Secret-Token","") != WEBHOOK_SECRET:
                self._send(403, {"ok": False}); return
            if not isinstance(body, dict) or "update_id" not in body:
                self._send(400, {"ok": False}); return
            process_update(body)
            self._send(200, {"ok": True})
        except Exception:
            logger.error("POST error: %s", traceback.format_exc())
            self._send(500, {"ok": False})
