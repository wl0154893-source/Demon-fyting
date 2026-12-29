import asyncio
import logging
import re
import sys
import datetime
import time
import random
import os
import json
import io
import shutil
import subprocess
import aiohttp
from urllib.parse import parse_qs
from typing import List, Dict, Optional, Tuple

from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession
from telethon.errors import (
    SessionPasswordNeededError,
    FloodWaitError,
    UserAlreadyParticipantError,
    InviteRequestSentError,
    MessageNotModifiedError,
    UserIsBlockedError,
    PeerIdInvalidError,
    AuthKeyUnregisteredError,
    UserDeactivatedError,
    SessionRevokedError,
    UserDeactivatedBanError,
    PasswordHashInvalidError
)
try:
    from telethon.errors import (
        InviteHashExpiredError, InviteHashInvalidError, ChatAdminRequiredError,
        UserNotParticipantError, ChannelPrivateError
    )
except Exception:
    class InviteHashExpiredError(Exception): pass
    class InviteHashInvalidError(Exception): pass
    class ChatAdminRequiredError(Exception): pass
    class UserNotParticipantError(Exception): pass
    class ChannelPrivateError(Exception): pass
from telethon.tl.functions.messages import (
    ImportChatInviteRequest, SendReactionRequest,
    GetMessagesViewsRequest, CheckChatInviteRequest
)
try:
    from telethon.tl.functions.messages import GetFullChatRequest
except Exception:
    GetFullChatRequest = None
try:
    from telethon.utils import get_peer_id as _get_peer_id
except Exception:
    _get_peer_id = None
try:
    from telethon.tl.functions.messages import HideChatJoinRequestRequest
except Exception:
    HideChatJoinRequestRequest = None
from telethon.tl.functions.channels import JoinChannelRequest, LeaveChannelRequest, GetFullChannelRequest, GetParticipantRequest
from telethon.tl.functions.account import UpdateStatusRequest, SetPrivacyRequest, UpdateProfileRequest, GetPasswordRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.functions.phone import JoinGroupCallRequest, LeaveGroupCallRequest
try:
    from telethon.tl.types import InputGroupCall
except Exception:
    InputGroupCall = None
try:
    from telethon.tl.types import InputGroupCallSlug
except Exception:
    InputGroupCallSlug = None
from telethon.tl.types import (
    PeerChannel,
    ReactionEmoji,
    InputPrivacyKeyStatusTimestamp,
    InputPrivacyValueAllowAll,
    InputPrivacyValueDisallowAll,
    DataJSON,
    ChannelParticipantAdmin,
    ChannelParticipantCreator
)

# ===== AUTO FFMPEG SETUP (multi-strategy + self-healing) =====
import platform
import tarfile
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FFMPEG_BIN_DIR = os.path.join(os.path.expanduser("~"), ".local", "bin")
FFMPEG_PATH = None
FFMPEG_LAST_TRY = 0.0
FFMPEG_LOCK = threading.Lock()
_ARCHIVE_EXT = (".tar", ".xz", ".gz", ".tgz", ".zip", ".part", ".txt", ".py", ".log", ".md", ".json", ".sha256")


def _is_exe(path):
    try:
        return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)
    except Exception:
        return False


def _runs_ok(path):
    """Binary sach me chal raha hai? (galat arch / adhura download pakadne ke liye)"""
    if not _is_exe(path):
        return False
    try:
        r = subprocess.run([path, "-version"], capture_output=True, timeout=20, check=False)
        blob = ((r.stdout or b"") + (r.stderr or b"")).lower()
        return b"ffmpeg version" in blob or r.returncode == 0
    except Exception:
        return False


def _search_locations():
    cands = []
    for d in (
        FFMPEG_BIN_DIR,
        os.path.expanduser("~/bin"),
        os.path.expanduser("~"),
        "/usr/bin", "/usr/local/bin", "/bin", "/snap/bin",
        "/opt/ffmpeg/bin", "/opt/ffmpeg",
        os.path.join(BASE_DIR, "bin"), BASE_DIR, os.getcwd(),
        "/data/data/com.termux/files/usr/bin",
    ):
        cands.append(os.path.join(d, "ffmpeg"))
    # pehle download kiye gaye static builds (ffmpeg-7.0, ffmpeg-linux-x64 ...)
    for d in (FFMPEG_BIN_DIR, os.path.expanduser("~"), BASE_DIR):
        try:
            for f in sorted(os.listdir(d)):
                low = f.lower()
                if low.startswith("ffmpeg") and not low.endswith(_ARCHIVE_EXT):
                    cands.append(os.path.join(d, f))
        except Exception:
            pass
    return cands


def _find_ffmpeg():
    p = shutil.which("ffmpeg")
    if p and _runs_ok(p):
        return p
    seen = set()
    for c in _search_locations():
        if c in seen:
            continue
        seen.add(c)
        if _runs_ok(c):
            return c
    return None


def _register_ffmpeg(fp):
    """Global path set karta hai + PATH/ENV update karta hai"""
    global FFMPEG_PATH
    if not fp:
        return None
    FFMPEG_PATH = fp
    d = os.path.dirname(os.path.abspath(fp))
    parts = [x for x in os.environ.get("PATH", "").split(os.pathsep) if x]
    if d and d not in parts:
        os.environ["PATH"] = os.pathsep.join([d] + parts)
    os.environ["FFMPEG_BINARY"] = fp
    os.environ["IMAGEIO_FFMPEG_EXE"] = fp
    probe = os.path.join(d, "ffprobe")
    if _is_exe(probe):
        os.environ["FFPROBE_BINARY"] = probe
    return fp


def _run_cmd(cmd, timeout=300):
    try:
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout, check=False)
        return r.returncode, ((r.stdout or "") + (r.stderr or ""))[-400:]
    except Exception as e:
        return -1, str(e)[:200]


def _try_pkg_manager():
    """apt / apk / dnf / yum / pacman / zypper — root ho to seedha, warna sudo -n"""
    is_root = (os.geteuid() == 0) if hasattr(os, "geteuid") else True
    sudo = "" if is_root else "sudo -n "
    seqs = []
    if shutil.which("apt-get"):
        seqs.append(f"DEBIAN_FRONTEND=noninteractive {sudo}apt-get install -y -qq ffmpeg")
        seqs.insert(0, f"{sudo}apt-get update -qq")
    if shutil.which("apk"):
        seqs.append(f"{sudo}apk add --no-cache ffmpeg")
    if shutil.which("dnf"):
        seqs.append(f"{sudo}dnf install -y ffmpeg")
        seqs.append(f"{sudo}dnf install -y ffmpeg-free")
    if shutil.which("yum"):
        seqs.append(f"{sudo}yum install -y ffmpeg")
    if shutil.which("pacman"):
        seqs.append(f"{sudo}pacman -Sy --noconfirm ffmpeg")
    if shutil.which("zypper"):
        seqs.append(f"{sudo}zypper --non-interactive install ffmpeg")
    for c in seqs:
        _run_cmd(c)
        fp = _find_ffmpeg()
        if fp:
            return fp
    return None


def _try_pip_imageio():
    """imageio-ffmpeg apne saath static ffmpeg binary laata hai (root ki zarurat nahi)"""
    try:
        os.makedirs(FFMPEG_BIN_DIR, exist_ok=True)
    except Exception:
        pass
    target = os.path.join(FFMPEG_BIN_DIR, "ffmpeg")
    for pip_cmd in ("python3 -m pip", "python -m pip", "pip3", "pip"):
        _run_cmd(f"{pip_cmd} install --quiet --upgrade imageio-ffmpeg", 420)
        try:
            import imageio_ffmpeg  # noqa: F401
            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            continue
        if not _runs_ok(exe):
            continue
        try:
            if not _runs_ok(target):
                shutil.copy2(exe, target)
                os.chmod(target, 0o755)
        except Exception:
            pass
        if _runs_ok(target):
            return target
        return exe
    return None


def _http_download(url, dest, timeout=240):
    tmp = dest + ".part"
    ok = False
    if shutil.which("curl"):
        rc, _ = _run_cmd(["curl", "-fL", "--retry", "2", "--max-time", str(timeout), "-o", tmp, url], timeout + 60)
        ok = (rc == 0)
    elif shutil.which("wget"):
        rc, _ = _run_cmd(["wget", "-q", "-T", str(timeout), "-O", tmp, url], timeout + 60)
        ok = (rc == 0)
    else:
        try:
            import urllib.request
            with urllib.request.urlopen(url, timeout=timeout) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f)
            ok = True
        except Exception:
            ok = False
    try:
        if ok and os.path.getsize(tmp) > 500000:
            os.replace(tmp, dest)
            return True
    except Exception:
        pass
    try:
        os.remove(tmp)
    except Exception:
        pass
    return False


def _extract_from_tar(archive, out_dir):
    try:
        with tarfile.open(archive, "r:*") as tf:
            for m in tf.getmembers():
                base = os.path.basename(m.name)
                if m.isfile() and base in ("ffmpeg", "ffprobe"):
                    src = tf.extractfile(m)
                    if not src:
                        continue
                    with src, open(os.path.join(out_dir, base), "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(os.path.join(out_dir, base), 0o755)
        return _runs_ok(os.path.join(out_dir, "ffmpeg"))
    except Exception:
        return False


def _try_static_download():
    """Package manager/pip fail ho to seedha static build download karta hai"""
    try:
        os.makedirs(FFMPEG_BIN_DIR, exist_ok=True)
    except Exception:
        return None
    arch = (platform.machine() or "").lower()
    arm = arch in ("aarch64", "arm64", "armv8l", "armv7l")

    # 1) single-file static binary (root/pip ki zarurat nahi)
    names = ("ffmpeg-linux-arm64", "ffprobe-linux-arm64") if arm else ("ffmpeg-linux-x64", "ffprobe-linux-x64")
    for name in names:
        out_name = "ffprobe" if "ffprobe" in name else "ffmpeg"
        dest = os.path.join(FFMPEG_BIN_DIR, out_name)
        if _runs_ok(dest):
            if out_name == "ffmpeg":
                return dest
            continue
        url = f"https://github.com/eugeneware/ffmpeg-static/releases/latest/download/{name}"
        if _http_download(url, dest) and _runs_ok(dest) and out_name == "ffmpeg":
            return dest

    # 2) tar.xz full build (ffmpeg + ffprobe)
    if arm:
        urls = [
            "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linuxarm64-gpl.tar.xz",
            "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz",
        ]
    else:
        urls = [
            "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz",
            "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz",
        ]
    for url in urls:
        archive = os.path.join(FFMPEG_BIN_DIR, "ffmpeg-dl.tar.xz")
        if not _http_download(url, archive, 300):
            continue
        if _extract_from_tar(archive, FFMPEG_BIN_DIR):
            try:
                os.remove(archive)
            except Exception:
                pass
            fp = os.path.join(FFMPEG_BIN_DIR, "ffmpeg")
            if _runs_ok(fp):
                return fp
    return None


_INSTALL_THREAD = None
_INSTALL_RUNNING = threading.Event()
_INSTALL_DONE = threading.Event()


def ensure_ffmpeg(verbose=True, force=False):
    """Har possible tarike se ffmpeg laata hai (ek hi baar chalega)."""
    global FFMPEG_LAST_TRY
    with FFMPEG_LOCK:
        FFMPEG_LAST_TRY = time.time()
        if _INSTALL_RUNNING.is_set() and not force:
            return _find_ffmpeg()
        _INSTALL_RUNNING.set()
    try:
        fp = _find_ffmpeg()
        if fp:
            _INSTALL_DONE.set()
            return _register_ffmpeg(fp)

        steps = (
            ("package manager", _try_pkg_manager),
            ("pip imageio-ffmpeg", _try_pip_imageio),
            ("static download", _try_static_download),
        )
        for label, fn in steps:
            try:
                found = fn()
            except Exception as e:
                found = None
                if verbose:
                    print(f"… ffmpeg via {label}: error ({e})")
            if found and _runs_ok(found):
                found = _register_ffmpeg(found)
                if verbose:
                    print(f"✅ FFmpeg ready ({label}): {found}")
                _INSTALL_DONE.set()
                return found
            if verbose:
                print(f"… ffmpeg via {label}: not available")

        if verbose:
            print("❌ FFmpeg auto-install fail hua.")
            print("   Manual (one line): sudo apt install -y ffmpeg")
        _INSTALL_DONE.set()
        return None
    finally:
        _INSTALL_RUNNING.clear()


def _start_ffmpeg_install(verbose=False):
    """Bot start hone me rukawat na ho — install background thread me"""
    global _INSTALL_THREAD
    if _INSTALL_THREAD and _INSTALL_THREAD.is_alive():
        return _INSTALL_THREAD
    if _INSTALL_RUNNING.is_set():
        return _INSTALL_THREAD
    _INSTALL_THREAD = threading.Thread(target=lambda: ensure_ffmpeg(verbose=verbose), daemon=True)
    _INSTALL_THREAD.start()
    return _INSTALL_THREAD


def get_ffmpeg(wait_seconds: float = 0):
    """Runtime check — install background me chal raha ho to wait_seconds tak wait karta hai"""
    if FFMPEG_PATH and _runs_ok(FFMPEG_PATH):
        return FFMPEG_PATH
    fp = _find_ffmpeg()
    if fp:
        return _register_ffmpeg(fp)
    _start_ffmpeg_install()
    if wait_seconds and _INSTALL_THREAD:
        _INSTALL_THREAD.join(wait_seconds)
    if FFMPEG_PATH and _runs_ok(FFMPEG_PATH):
        return FFMPEG_PATH
    return _find_ffmpeg()


def ffmpeg_version(fp=None):
    fp = fp or get_ffmpeg()
    if not fp:
        return ""
    try:
        r = subprocess.run([fp, "-version"], capture_output=True, text=True, timeout=20, check=False)
        first = (r.stdout or "").splitlines()[0] if r.stdout else ""
        return first.strip()
    except Exception:
        return ""


# Startup pe quick check; na mile to background me install shuru
FFMPEG_PATH = _find_ffmpeg()
if FFMPEG_PATH:
    _register_ffmpeg(FFMPEG_PATH)
    print(f"🎬 FFmpeg mil gaya: {FFMPEG_PATH}")
else:
    print("🎬 FFmpeg nahi mila — background me install shuru kar diya (bot start hote rahega)")
    _start_ffmpeg_install(verbose=True)

# ===== PYTGCALLS v3 =====
try:
    from pytgcalls import PyTgCalls
    from pytgcalls.types import MediaStream
    try:
        from pytgcalls.types import GroupCallConfig
    except Exception:
        GroupCallConfig = None
    try:
        from pytgcalls.types import CallConfig
    except Exception:
        CallConfig = None
    PYTGCALLS_AVAILABLE = True
except Exception as e:
    print(f"⚠️ py-tgcalls import failed: {e}")
    PyTgCalls = None
    MediaStream = None
    GroupCallConfig = None
    CallConfig = None
    PYTGCALLS_AVAILABLE = False

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

# ================= CONFIG =================
API_ID = 32626721
API_HASH = "367c552c17141e2f1a417282b0e3a749"
BOT_TOKEN = "8808798538:AAF7hom7HNaXfU6b8aVwil0wZaoZDOLV6go"

ADMIN_USERNAME = "@IndianDemonCanDevoloper"
DEFAULT_OWNER_IDS = [8406757464]

MIN_ACCOUNTS_REQUIRED = 5
KEEP_ALIVE_INTERVAL = 12
START_TIME = datetime.datetime.now()

DEFAULT_VOICE_PATH = "default_voice.ogg"
VOICE_FOLDER = "voices"
os.makedirs(VOICE_FOLDER, exist_ok=True)

# ================= STATE =================
active_clients: Dict[str, TelegramClient] = {}
task_states = {}
VC_MONITORS: Dict[str, asyncio.Task] = {}
VC_MIC_STATUS: Dict[str, bool] = {}
VC_ENTITIES: Dict[str, object] = {}
VC_CALLS: Dict[str, object] = {}
VC_STREAM_TASKS: Dict[str, asyncio.Task] = {}
VC_STREAM_META: Dict[str, dict] = {}
VC_WAITING: Dict[str, bool] = {}
VC_LAST_ERROR: Dict[str, str] = {}
VC_CONTROL_CHAT: Dict[str, int] = {}
VC_INVITE_HASH: Dict[str, str] = {}
VC_CONF: Dict[str, dict] = {}
VC_MONITOR_INTERVAL = 10
VC_MONITOR_MAX_TRIES = 900
SHUTDOWN = False

account_modes = {}
temp_online_until = {}
next_random_toggle = {}

IN_MEMORY_SESSIONS: Dict[str, str] = {}
IN_MEMORY_APPROVED: Dict[int, dict] = {}
IN_MEMORY_PAID_USERS: Dict[int, dict] = {}
IN_MEMORY_OWNERS: set = set(DEFAULT_OWNER_IDS)
IN_MEMORY_HISTORY: List[dict] = []
IN_MEMORY_BOT_USERS: set = set()
USER_ACCOUNTS_MAP: Dict[int, List[str]] = {}

MAINTENANCE_MODE = False
BANNED_USERS: set = set()
ACCOUNT_REQUIREMENT_ON = True
ACCOUNT_BYPASS_USERS: set = set()
ADMIN_USERS: set = set()


# ================= HELPERS =================
async def is_owner(user_id: int) -> bool:
    return user_id in IN_MEMORY_OWNERS


async def is_admin(user_id: int) -> bool:
    return user_id in IN_MEMORY_OWNERS or user_id in ADMIN_USERS


async def get_user_active_accounts_count(user_id: int) -> int:
    if await is_owner(user_id):
        return len(active_clients)
    phones = USER_ACCOUNTS_MAP.get(user_id, [])
    active_user_phones = [p for p in phones if p in active_clients]
    USER_ACCOUNTS_MAP[user_id] = active_user_phones
    return len(active_user_phones)


async def check_user_access(user_id: int) -> bool:
    if user_id in BANNED_USERS:
        return False
    if MAINTENANCE_MODE and not await is_admin(user_id):
        return False
    if await is_admin(user_id):
        return True
    if user_id in IN_MEMORY_PAID_USERS:
        return True
    if user_id in ACCOUNT_BYPASS_USERS:
        return True
    if not ACCOUNT_REQUIREMENT_ON:
        return True
    return (await get_user_active_accounts_count(user_id)) >= MIN_ACCOUNTS_REQUIRED


async def is_client_admin(client: TelegramClient, entity) -> bool:
    try:
        permissions = await client.get_permissions(entity)
        if permissions and (permissions.is_admin or permissions.is_creator):
            return True
    except Exception:
        pass
    return False


async def resolve_user(bot_client, input_text: str):
    input_text = input_text.strip().replace("https://t.me/", "").replace("@", "")
    try:
        if input_text.isdigit():
            user_id = int(input_text)
            try:
                entity = await bot_client.get_entity(user_id)
                username_str = f"@{entity.username}" if getattr(entity, 'username', None) else ""
                full_name = f"{getattr(entity, 'first_name', '') or ''} {getattr(entity, 'last_name', '') or ''}".strip() or "User"
                return user_id, username_str, f"{full_name} ({username_str})" if username_str else full_name
            except Exception:
                return user_id, "", f"User ID: {user_id}"
        else:
            entity = await bot_client.get_entity(input_text)
            user_id = entity.id
            username_str = f"@{entity.username}" if getattr(entity, 'username', None) else f"@{input_text}"
            full_name = f"{getattr(entity, 'first_name', '') or ''} {getattr(entity, 'last_name', '') or ''}".strip() or input_text
            return user_id, username_str, f"{full_name} ({username_str})"
    except Exception:
        if input_text.isdigit():
            return int(input_text), "", f"User ID: {input_text}"
        return None, None, None


async def get_all_sessions():
    return IN_MEMORY_SESSIONS


async def add_session(phone, session_str, user_id=None):
    IN_MEMORY_SESSIONS[phone] = session_str
    if user_id:
        USER_ACCOUNTS_MAP.setdefault(user_id, [])
        if phone not in USER_ACCOUNTS_MAP[user_id]:
            USER_ACCOUNTS_MAP[user_id].append(phone)


async def remove_session_db(phone: str):
    IN_MEMORY_SESSIONS.pop(phone, None)
    if phone in active_clients:
        try:
            await active_clients[phone].disconnect()
        except Exception:
            pass
        active_clients.pop(phone, None)
    account_modes.pop(phone, None)
    temp_online_until.pop(phone, None)
    next_random_toggle.pop(phone, None)
    VC_MIC_STATUS.pop(phone, None)
    VC_ENTITIES.pop(phone, None)
    for uid, plist in USER_ACCOUNTS_MAP.items():
        if phone in plist:
            plist.remove(phone)


async def log_activity(phone, action, target, status):
    IN_MEMORY_HISTORY.append({
        'phone': phone, 'action': action, 'target': target, 'status': status,
        'timestamp': datetime.datetime.utcnow()
    })


async def get_today_joins():
    today = datetime.datetime.now().date()
    min_time = datetime.datetime.combine(today, datetime.time.min)
    return sum(1 for d in IN_MEMORY_HISTORY if d.get('action') == 'JOIN' and d.get('timestamp', datetime.datetime.min) >= min_time)


def get_uptime():
    diff = datetime.datetime.now() - START_TIME
    minutes = int(diff.total_seconds() / 60)
    if minutes < 60:
        return f"{minutes}M"
    elif minutes < 1440:
        return f"{minutes // 60}H {minutes % 60}M"
    return f"{minutes // 1440}D {minutes % 1440 // 60}H"


async def set_account_status(client, phone: str, is_online: bool):
    try:
        if is_online:
            await client(SetPrivacyRequest(key=InputPrivacyKeyStatusTimestamp(), rules=[InputPrivacyValueAllowAll()]))
            await client(UpdateStatusRequest(offline=False))
        else:
            await client(SetPrivacyRequest(key=InputPrivacyKeyStatusTimestamp(), rules=[InputPrivacyValueDisallowAll()]))
            await client(UpdateStatusRequest(offline=True))
    except Exception:
        pass


def trigger_temp_online(phone: str, duration_seconds: int = 90):
    temp_online_until[phone] = time.time() + duration_seconds + random.randint(0, 30)


async def keep_alive(client, phone: str):
    last_applied_status = None
    while True:
        try:
            if not await client.get_me():
                await remove_session_db(phone)
                break
            now = time.time()
            should_be_online = False
            if phone in temp_online_until and now < temp_online_until[phone]:
                should_be_online = True
            else:
                if next_random_toggle.get(phone, 0) < now:
                    if random.random() < 0.35:
                        should_be_online = True
                        temp_online_until[phone] = now + random.randint(60, 120)
                    next_random_toggle[phone] = now + random.randint(300, 900)
            # VC me hai to status request bilkul mat bhejo — isse group call se account gir jata hai
            if phone in VC_CALLS:
                await asyncio.sleep(KEEP_ALIVE_INTERVAL)
                continue
            if last_applied_status != should_be_online:
                await set_account_status(client, phone, is_online=should_be_online)
                last_applied_status = should_be_online
        except (AuthKeyUnregisteredError, UserDeactivatedError, SessionRevokedError, UserDeactivatedBanError):
            await remove_session_db(phone)
            break
        except Exception:
            pass
        await asyncio.sleep(KEEP_ALIVE_INTERVAL)


async def start_saved_clients():
    for phone, session_str in (await get_all_sessions()).items():
        try:
            client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
            await client.connect()
            if await client.is_user_authorized():
                active_clients[phone] = client
                account_modes[phone] = "SMART_MIXED"
                next_random_toggle[phone] = time.time() + random.randint(10, 300)
                asyncio.create_task(keep_alive(client, phone))
        except Exception:
            pass


def parse_target(link: str):
    link = link.strip()
    username_match = re.search(r"(?:t\.me/|@)([a-zA-Z0-9_]{5,32})", link)
    if username_match and "joinchat" not in link and "/c/" not in link:
        return ("public", username_match.group(1))
    invite_match = re.search(r"t\.me/(?:\+|joinchat/)([a-zA-Z0-9_-]+)", link)
    if invite_match:
        return ("private", invite_match.group(1))
    return (None, None)


def parse_vc_link(link: str):
    info = parse_vc_link_info(link)
    return info.get('is_private', False), info.get('identifier')


def parse_vc_link_info(link: str) -> dict:
    """VC / call link parse karta hai (videochat, voicechat, livestream invite hash ke saath).
    Supported:
      t.me/<username>?videochat=<hash> | ?videochat | ?voicechat=<hash> | ?voicechat | ?livestream=<hash>
      t.me/+<invite>?videochat=<hash> | t.me/joinchat/<invite>?videochat=<hash>
      plain @username / t.me/<username> / t.me/+invite
      t.me/call/<slug>  -> E2E conference call (kind='conference')
    Returns: {ok, kind, is_private, identifier, invite_hash, is_livestream, conference_slug, error}
    """
    out = {'ok': False, 'kind': 'group_call', 'is_private': False, 'identifier': None,
           'invite_hash': None, 'is_livestream': False, 'conference_slug': None, 'error': None}
    raw = (link or "").strip().replace(" ", "")
    if not raw:
        out['error'] = "Link khali hai"
        return out
    s = raw
    # tg://resolve?domain=... handled loosely
    s = re.sub(r'^tg:(//)?', '', s, flags=re.I)
    s = re.sub(r'^(https?://)?(www\.)?(t\.me|telegram\.me|telegram\.dog)/', '', s, flags=re.I)
    s = s.lstrip('/')
    # drop fragment
    s = s.split('#')[0]
    base, _, query = s.partition('?')
    base = base.rstrip('/')
    params = parse_qs(query, keep_blank_values=True)
    # tg://resolve?domain=xxx&videochat=hash  -> domain ko base banao
    if 'domain' in params and params['domain']:
        base = params['domain'][0].strip()
    for k in ('videochat', 'voicechat', 'livestream'):
        if k in params:
            vals = params.get(k) or ['']
            v = (vals[0] or '').strip().replace(' ', '+')
            if k == 'livestream':
                out['is_livestream'] = True
            if v:
                out['invite_hash'] = v
    low = base.lower()
    if low.startswith('call/'):
        slug_val = base.split('/', 1)[1]
        if slug_val:
            out['kind'] = 'conference'
            out['conference_slug'] = slug_val
            out['ok'] = True
            return out
    if low == 'call' and params.get('slug') and params['slug'][0].strip():
        out['kind'] = 'conference'
        out['conference_slug'] = params['slug'][0].strip()
        out['ok'] = True
        return out
    if low.startswith('c/') or low.startswith('addlist/') or low.startswith('addstickers/'):
        out['error'] = "Ye VC link nahi hai"
        return out
    if low.startswith('joinchat/'):
        ident = base.split('/', 1)[1]
        if not ident:
            out['error'] = "Invite hash missing"
            return out
        out['is_private'] = True
        out['identifier'] = ident
        out['ok'] = True
        return out
    if base.startswith('+'):
        ident = base[1:]
        if not ident:
            out['error'] = "Invite hash missing"
            return out
        out['is_private'] = True
        out['identifier'] = ident
        out['ok'] = True
        return out
    ident = base.split('/')[0].replace('@', '')
    if not ident:
        out['error'] = "Username missing"
        return out
    out['identifier'] = ident
    out['ok'] = True
    return out


async def send_reaction_normal(client, peer, msg_id, emoji):
    try:
        await client(SendReactionRequest(peer=peer, msg_id=msg_id, reaction=[ReactionEmoji(emoticon=emoji)]))
        return True, None
    except Exception as e:
        return False, str(e)


async def view_post(client, peer, msg_id):
    try:
        await client(GetMessagesViewsRequest(peer=peer, id=[msg_id], increment=True))
        return True, None
    except Exception as e:
        return False, str(e)


async def resolve_post_peer(link, link_type, target):
    try:
        clean = link.replace('https://', '').replace('http://', '').strip()
        if 't.me/c/' in clean:
            parts = clean.split('t.me/c/')[1].split('/')
            return PeerChannel(abs(int(parts[0]))), int(parts[1].split('?')[0])
        parts = clean.split('t.me/')[1].split('/')
        return parts[0], int(parts[1].split('?')[0])
    except Exception:
        return None, None


def get_stop_button():
    return [[Button.inline("⛔ FORCE STOP", b"force_stop")]]


def get_cancel():
    return [[Button.inline("🔙 BACK", b"back")]]


async def interruptible_sleep(seconds: float, chat_id: int) -> bool:
    step = 0.2
    elapsed = 0.0
    while elapsed < seconds:
        if task_states.get(chat_id, {}).get('cancel'):
            return True
        await asyncio.sleep(step)
        elapsed += step
    return False


# ================= AUDIO HELPERS =================
def get_audio_duration(file_path: str) -> float:
    """Audio duration exact nikalta hai ffprobe/ffmpeg se"""
    try:
        if not FFMPEG_PATH:
            return 0.0
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            res = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", file_path],
                capture_output=True, text=True, check=False
            )
            if res.stdout.strip():
                return float(res.stdout.strip())
        res = subprocess.run([FFMPEG_PATH, "-i", file_path], capture_output=True, text=True, check=False)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", res.stderr)
        if m:
            h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
            return h * 3600 + mi * 60 + s
    except Exception:
        pass
    return 0.0


# ================= VOICE CONVERT (stable stream, cached) =================
_CONVERT_CACHE: Dict[str, str] = {}
_CONVERT_VERSION = "v3"


def convert_to_opus_ogg(input_path: str) -> str:
    """Kisi bhi audio/video ko Telegram streamable OGG Opus (CBR 48kHz) me convert karta hai.
    CBR + genpts use karte hain kyunki VBR / bad timestamps se stream beech me ruk jata hai."""
    if not FFMPEG_PATH:
        return input_path
    try:
        src = os.path.abspath(input_path)
        key = f"{src}|{int(os.path.getmtime(src))}|{os.path.getsize(src)}|{_CONVERT_VERSION}"
        cached = _CONVERT_CACHE.get(key)
        if cached and os.path.exists(cached) and os.path.getsize(cached) > 1024:
            return cached
        out = os.path.join(VOICE_FOLDER, f"conv_{int(time.time())}_{random.randint(100000, 999999)}.ogg")
        subprocess.run(
            [FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error",
             "-i", src,
             "-vn", "-sn", "-dn",
             "-map", "0:a:0",
             "-fflags", "+genpts",
             "-c:a", "libopus", "-b:a", "64k",
             "-ar", "48000", "-ac", "2",
             "-vbr", "off", "-compression_level", "10",
             "-application", "audio",
             "-avoid_negative_ts", "make_zero",
             out],
            capture_output=True, text=True, check=False, timeout=3600
        )
        if os.path.exists(out) and os.path.getsize(out) > 1024:
            _CONVERT_CACHE[key] = out
            return out
        logger.warning("convert fail: empty output")
    except Exception as e:
        logger.warning(f"convert_to_opus_ogg fail: {e}")
    return input_path


# ================= MEMBERSHIP (JOIN-REQUEST / APPROVAL WALE GROUPS) =================
async def _is_member(client, entity) -> Optional[bool]:
    """None = pata nahi chala"""
    try:
        me = await client.get_me()
        await client(GetParticipantRequest(channel=entity, participant=me.id))
        return True
    except UserNotParticipantError:
        return False
    except Exception:
        try:
            await client.get_permissions(entity)
            return True
        except Exception:
            return None


async def _auto_approve_join(client, entity) -> bool:
    """Hamare pool ka koi account us group me admin ho to pending join request khud approve kar deta hai —
    isse target account ko admin ke kehne ka intezaar nahi karna padta."""
    if HideChatJoinRequestRequest is None or entity is None:
        return False
    try:
        me = await client.get_me()
    except Exception:
        return False
    for other_phone, other in list(active_clients.items()):
        if other is client:
            continue
        try:
            if not await is_client_admin(other, entity):
                continue
            await other(HideChatJoinRequestRequest(peer=entity, user_id=me.id, approved=True))
            logger.info(f"Auto-approved join request of {me.id} using {other_phone}")
            await asyncio.sleep(1.0)
            return True
        except Exception:
            continue
    return False


async def _resolve_entity_any(client, identifier, is_private):
    """(entity, status) -> status: 'member' | 'pending' | 'error'"""
    entity = None

    if is_private:
        try:
            upd = await client(ImportChatInviteRequest(identifier))
            chats = getattr(upd, 'chats', None)
            if chats:
                return chats[0], 'member'
        except UserAlreadyParticipantError:
            pass
        except InviteRequestSentError:
            logger.info("Join request sent (approval required)")
        except FloodWaitError as e:
            await asyncio.sleep(min(getattr(e, 'seconds', 5), 30))
        except Exception as e:
            logger.warning(f"ImportChatInvite warn: {e}")
        try:
            info = await client(CheckChatInviteRequest(identifier))
            if hasattr(info, 'chat'):
                entity = info.chat
        except Exception:
            entity = None
    else:
        try:
            await client(JoinChannelRequest(identifier))
        except UserAlreadyParticipantError:
            pass
        except InviteRequestSentError:
            logger.info("Join request sent (approval required)")
        except Exception as e:
            logger.warning(f"JoinChannelRequest warn: {e}")
        try:
            entity = await client.get_entity(identifier)
        except Exception:
            async for dialog in client.iter_dialogs():
                u = (getattr(dialog.entity, 'username', '') or '').lower()
                if u and u == str(identifier).lower():
                    entity = dialog.entity
                    break

    if entity is None:
        return None, 'error'

    member = await _is_member(client, entity)
    if member:
        return entity, 'member'

    # member nahi hai -> agar hamare paas admin account hai to approve karke dobara try
    if await _auto_approve_join(client, entity):
        try:
            if is_private:
                upd = await client(ImportChatInviteRequest(identifier))
                chats = getattr(upd, 'chats', None)
                if chats:
                    entity = chats[0]
            else:
                await client(JoinChannelRequest(identifier))
        except Exception:
            pass
        await asyncio.sleep(1.0)
        if await _is_member(client, entity):
            return entity, 'member'

    return entity, 'pending'


# ================= VC CALL HELPERS (ADMIN-FREE) =================
def _random_call_params() -> str:
    """Muted join ke liye valid WebRTC params (koi media nahi bhejta, sirf join)"""
    import hashlib
    ufrag = ''.join(random.choice('abcdefghijklmnopqrstuvwxyz0123456789') for _ in range(8))
    pwd = ''.join(random.choice('abcdefghijklmnopqrstuvwxyz0123456789') for _ in range(24))
    raw = os.urandom(32)
    fp = ':'.join(f"{b:02X}" for b in hashlib.sha256(raw).digest())
    return json.dumps({
        "ufrag": ufrag,
        "pwd": pwd,
        "fingerprints": [{"hash": "sha-256", "setup": "active", "fingerprint": fp}],
        "ssrc": random.randint(100000000, 999999999),
    })


def _peer_of(entity):
    """Marked peer id (-100... channel / -... chat) — py-tgcalls isi format me leta hai.
    entity.id (positive) dene par engine use user samajh leta tha aur join fail hota tha."""
    if entity is None:
        return None
    try:
        if _get_peer_id is not None:
            return _get_peer_id(entity)
    except Exception:
        pass
    return getattr(entity, 'id', None)


async def _get_active_call(client, entity):
    """VC live hai ya nahi — supergroup/channel aur normal group dono ke liye."""
    # 1) channel / supergroup
    try:
        full = await client(GetFullChannelRequest(entity))
        call = getattr(getattr(full, 'full_chat', None), 'call', None)
        if call:
            return call
    except Exception as e:
        logger.debug(f"GetFullChannelRequest fail: {e}")
    # 2) basic group (chat)
    if GetFullChatRequest is not None:
        try:
            full = await client(GetFullChatRequest(entity.id))
            call = getattr(getattr(full, 'full_chat', None), 'call', None)
            if call:
                return call
        except Exception as e:
            logger.debug(f"GetFullChatRequest fail: {e}")
    # 3) cached dialog entity se ek aur koshish (kabhi entity stale hoti hai)
    try:
        fresh = await client.get_entity(_peer_of(entity))
        if fresh is not entity:
            full = await client(GetFullChannelRequest(fresh))
            call = getattr(getattr(full, 'full_chat', None), 'call', None)
            if call:
                return call
    except Exception:
        pass
    return None


def _as_input_call(call):
    if InputGroupCall is None or call is None:
        return call
    try:
        return InputGroupCall(id=call.id, access_hash=call.access_hash)
    except Exception:
        return call


async def _vc_participant_ids(client, entity, call):
    """VC me kaun kaun hai (ids list). Fail ho to None."""
    try:
        from telethon.tl.functions.phone import GetGroupParticipantsRequest
        res = await client(GetGroupParticipantsRequest(call=_as_input_call(call), ids=[], sources=[], offset='', limit=200))
        ids = []
        for p in getattr(res, 'participants', []) or []:
            pid = getattr(getattr(p, 'peer', None), 'user_id', None)
            if pid:
                ids.append(pid)
        return ids
    except Exception:
        return None


async def _am_i_in_call(client, entity, call) -> Optional[bool]:
    try:
        me = await client.get_me()
    except Exception:
        return None
    ids = await _vc_participant_ids(client, entity, call)
    if ids is None:
        return None
    return me.id in ids


async def _do_join_vc(client, entity, muted: bool = True, invite_hash: Optional[str] = None):
    """Bina admin ke sirf VC me enter (raw JoinGroupCall) — VC pehle se ON honi chahiye"""
    call = await _get_active_call(client, entity)
    if not call:
        return False, "VC active nahi hai"
    try:
        me = await client.get_input_entity('me')
        kwargs = {}
        if invite_hash:
            kwargs['invite_hash'] = invite_hash
        await client(JoinGroupCallRequest(
            call=_as_input_call(call), join_as=me, muted=muted, video_stopped=True,
            params=_random_call_params(), **kwargs
        ))
        return True, "Joined VC (muted)"
    except Exception as e:
        return False, str(e)[:80]


def _media_stream(path: str, offset: float = 0.0):
    kwargs = {}
    if offset and offset > 1:
        kwargs['ffmpeg_parameters'] = f"-ss {offset:.2f}"
    try:
        return MediaStream(path, **kwargs)
    except TypeError:
        try:
            return MediaStream(path)
        except Exception:
            return MediaStream(path)


async def _cleanup_engine(phone: str, entity=None):
    task = VC_STREAM_TASKS.pop(phone, None)
    if task and not task.done():
        task.cancel()
    engine = VC_CALLS.pop(phone, None)
    conf_meta = VC_CONF.pop(phone, None) if 'VC_CONF' in globals() else None
    if engine:
        try:
            await _engine_leave(engine, entity=entity, conf_chat_id=(conf_meta or {}).get('chat_id'))
        except Exception:
            pass
        try:
            await engine.stop()
        except Exception:
            pass


async def _wait_stream_end(phone: str, duration: float, entity):
    """Stream khatam hone tak call ko zinda rakhta hai; agar account VC se gir jaye to resume karta hai."""
    started = time.time()
    meta = VC_STREAM_META.get(phone, {})
    voice_path = meta.get('voice_path')
    grace = 20
    tick = 0
    while phone in VC_CALLS:
        try:
            elapsed = time.time() - started
            if duration and duration > 0 and elapsed > (duration + grace):
                await _cleanup_engine(phone, entity)
                VC_STREAM_META.pop(phone, None)
                logger.info(f"Stream finished cleanly: {phone} ({elapsed:.0f}s)")
                return
            await asyncio.sleep(5)
            tick += 1
            client = active_clients.get(phone)
            engine = VC_CALLS.get(phone)
            if not client or not engine:
                return
            if tick % 6 != 0:      # har 30s me ek baar hi server check
                continue
            call = await _get_active_call(client, entity)
            if not call:
                logger.warning(f"VC band ho gaya: {phone}")
                VC_STREAM_META.pop(phone, None)
                return
            inside = await _am_i_in_call(client, entity, call)
            if inside is False and voice_path:
                offset = min(elapsed, max(duration - 3, 0))
                logger.warning(f"{phone} VC se nikal gaya — {offset:.0f}s se resume")
                try:
                    media = _media_stream(voice_path, offset=offset)
                    if GroupCallConfig is not None:
                        await engine.play(_peer_of(entity), media, config=GroupCallConfig(auto_start=False))
                    else:
                        await engine.play(_peer_of(entity), media)
                    started = time.time() - offset
                except Exception as e:
                    logger.warning(f"resume fail {phone}: {e}")
                    await asyncio.sleep(5)
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.warning(f"watchdog {phone}: {e}")
            await asyncio.sleep(5)


def _make_gc_config(auto_start: bool = False, invite_hash: Optional[str] = None):
    """py-tgcalls ke GroupCallConfig ko har version ke saath compatible banata hai."""
    if GroupCallConfig is None:
        return None
    if invite_hash:
        try:
            return GroupCallConfig(auto_start=auto_start, invite_hash=invite_hash)
        except TypeError:
            try:
                return GroupCallConfig(invite_hash=invite_hash)
            except TypeError:
                pass
    try:
        return GroupCallConfig(auto_start=auto_start)
    except TypeError:
        try:
            return GroupCallConfig()
        except TypeError:
            return None


async def _start_pytgcalls_voice(client, phone, entity, voice_path, invite_hash: Optional[str] = None):
    """Returns (ok, msg, needs_start) — needs_start=True matlab VC hi live nahi hai."""
    if not PYTGCALLS_AVAILABLE:
        return False, "py-tgcalls NOT installed", False
    if not voice_path or not os.path.exists(voice_path):
        return False, "voice file missing", False
    if not invite_hash:
        invite_hash = VC_INVITE_HASH.get(phone)
    elif invite_hash:
        VC_INVITE_HASH[phone] = invite_hash

    # ffmpeg abhi na ho to install poora hone tak wait (max 3 min)
    ffmpeg_bin = get_ffmpeg()
    if not ffmpeg_bin:
        try:
            ffmpeg_bin = await asyncio.get_event_loop().run_in_executor(None, lambda: get_ffmpeg(wait_seconds=180))
        except Exception as e:
            logger.error(f"ffmpeg install wait error: {e}")
            ffmpeg_bin = None
    if not ffmpeg_bin:
        return False, "ffmpeg missing — server pe: sudo apt install -y ffmpeg", False

    try:
        stream_file = convert_to_opus_ogg(voice_path)
        duration = get_audio_duration(stream_file)
        if duration <= 0:
            duration = get_audio_duration(voice_path)
        logger.info(f"Voice ready: {stream_file} | duration={duration:.1f}s")

        await _cleanup_engine(phone, entity)

        engine = PyTgCalls(client)
        await engine.start()
        peer = _peer_of(entity)

        # 1) VC pehle se live hai -> bina admin ke join (invite_hash ho to usse bhi bhejte hain)
        try:
            gc_cfg = _make_gc_config(auto_start=False, invite_hash=invite_hash)
            if gc_cfg is not None:
                await engine.play(peer, _media_stream(stream_file), config=gc_cfg)
            else:
                await engine.play(peer, _media_stream(stream_file))
            VC_CALLS[phone] = engine
            VC_ENTITIES[phone] = entity
            VC_STREAM_META[phone] = {'voice_path': stream_file, 'duration': duration, 'started': time.time()}
            VC_STREAM_TASKS[phone] = asyncio.create_task(_wait_stream_end(phone, duration, entity))
            VC_LAST_ERROR.pop(phone, None)
            return True, "Streaming (existing VC)", False
        except Exception as e1:
            logger.warning(f"Join without admin fail {phone}: {e1}")
            first_err = e1

        # 2) VC live hai lekin join fail hua? -> asli error do, "VC live nahi" mat bolo
        call = await _get_active_call(client, entity)
        if call:
            try:
                await engine.stop()
            except Exception:
                pass
            err_txt = f"{type(first_err).__name__}: {str(first_err)[:80]}"
            VC_LAST_ERROR[phone] = err_txt
            return False, f"VC join fail: {err_txt}", False

        # 3) VC hi live nahi hai -> khud start karne ki koshish (sirf admin kar sakta hai)
        if GroupCallConfig is not None:
            try:
                await engine.play(peer, _media_stream(stream_file), config=_make_gc_config(auto_start=True, invite_hash=invite_hash))
                VC_CALLS[phone] = engine
                VC_ENTITIES[phone] = entity
                VC_STREAM_META[phone] = {'voice_path': stream_file, 'duration': duration, 'started': time.time()}
                VC_STREAM_TASKS[phone] = asyncio.create_task(_wait_stream_end(phone, duration, entity))
                VC_LAST_ERROR.pop(phone, None)
                return True, "Streaming (VC started by this account)", False
            except Exception as e2:
                logger.warning(f"auto_start fail {phone}: {e2}")
                VC_LAST_ERROR[phone] = f"auto_start: {str(e2)[:80]}"

        try:
            await engine.stop()
        except Exception:
            pass
        return False, "VC abhi live nahi — start hote hi auto-join hoga", True
    except Exception as e:
        logger.error(f"PYTGCALLS_FATAL ({phone}): {repr(e)}")
        return False, f"{type(e).__name__}: {str(e)[:60]}", False


# ================= E2E CONFERENCE CALL (t.me/call/<slug>) =================
def _conf_chat_id(slug: str) -> int:
    """Conference ke liye stable synthetic positive chat_id.
    py-tgcalls 3.x me conference path CallConfig(conference=...) ke saath chalti hai,
    aur play() me CallConfig sirf positive chat_id (p2p slot) par allow hoti hai."""
    import zlib
    return 1000000000 + (zlib.crc32(str(slug).encode()) % 800000000)


async def _engine_leave(engine, entity=None, conf_chat_id=None) -> bool:
    """Engine se leave karne ka version-safe helper (naye pytgcalls me leave_call, purane me leave_group_call)."""
    try:
        if conf_chat_id is not None and hasattr(engine, 'leave_call'):
            await asyncio.wait_for(engine.leave_call(conf_chat_id), timeout=10)
            return True
    except Exception:
        pass
    try:
        if entity is not None:
            if hasattr(engine, 'leave_call'):
                await asyncio.wait_for(engine.leave_call(_peer_of(entity)), timeout=10)
                return True
            await asyncio.wait_for(engine.leave_group_call(_peer_of(entity)), timeout=10)
            return True
    except Exception:
        pass
    return False


async def _conf_raw_leave(client, slug: str) -> bool:
    """Raw LeaveGroupCallRequest via slug (jab engine available na ho)."""
    if InputGroupCallSlug is None or LeaveGroupCallRequest is None:
        return False
    try:
        await asyncio.wait_for(
            client(LeaveGroupCallRequest(call=InputGroupCallSlug(slug), source=0)), timeout=8
        )
        return True
    except Exception as e:
        logger.debug(f"conf raw leave fail: {e}")
        return False


async def _wait_stream_end_conf(phone: str, duration: float, chat_id: int, slug: str):
    """Conference stream khatam hone tak call zinda rakhta hai, phir automatically leave."""
    started = time.time()
    grace = 20
    try:
        while phone in VC_CALLS:
            await asyncio.sleep(3)
            elapsed = time.time() - started
            if duration and duration > 0 and elapsed > (duration + grace):
                engine = VC_CALLS.pop(phone, None)
                VC_STREAM_META.pop(phone, None)
                VC_CONF.pop(phone, None)
                if engine is not None:
                    await _engine_leave(engine, conf_chat_id=chat_id)
                    try:
                        await engine.stop()
                    except Exception:
                        pass
                logger.info(f"Conference stream finished: {phone} ({elapsed:.0f}s)")
                return
    except asyncio.CancelledError:
        return
    except Exception as e:
        logger.warning(f"conf watchdog {phone}: {e}")


async def _start_conference_voice(client, phone, slug: str, voice_path):
    """t.me/call/<slug> E2E conference me join karke voice stream karta hai.
    Returns (ok, msg, needs_start)."""
    if not PYTGCALLS_AVAILABLE:
        return False, "py-tgcalls NOT installed", False
    if InputGroupCallSlug is None or CallConfig is None:
        return False, "conference support missing (library purani hai)", False
    if not voice_path or not os.path.exists(voice_path):
        return False, "voice file missing", False

    ffmpeg_bin = get_ffmpeg()
    if not ffmpeg_bin:
        try:
            ffmpeg_bin = await asyncio.get_event_loop().run_in_executor(None, lambda: get_ffmpeg(wait_seconds=180))
        except Exception:
            ffmpeg_bin = None
    if not ffmpeg_bin:
        return False, "ffmpeg missing — server pe: sudo apt install -y ffmpeg", False

    chat_id = _conf_chat_id(slug)
    engine = None
    try:
        stream_file = convert_to_opus_ogg(voice_path)
        duration = get_audio_duration(stream_file)
        if duration <= 0:
            duration = get_audio_duration(voice_path)
        logger.info(f"Conference voice ready: {stream_file} | duration={duration:.1f}s | slug={slug[:8]}...")

        await _cleanup_engine(phone, None)
        VC_CONF.pop(phone, None)

        engine = PyTgCalls(client)
        await engine.start()

        # slug ko pytgcalls ke cache me daalo + get_input_call patch karo
        bind = getattr(getattr(engine, '_app', None), '_bind_client', None)
        cache = getattr(bind, '_cache', None)
        if cache is not None:
            try:
                cache.set_call(chat_id, InputGroupCallSlug(slug))
            except Exception as e:
                logger.warning(f"conf set_call warn: {e}")
        if cache is not None and hasattr(cache, 'get_chat_id'):
            _orig_gcid = cache.get_chat_id

            def _slug_gcid(call_id):
                r = _orig_gcid(call_id)
                if r is None and isinstance(call_id, str):
                    return chat_id
                return r

            cache.get_chat_id = _slug_gcid
        if bind is not None and hasattr(bind, 'get_input_call'):
            _orig_gic = bind.get_input_call

            async def _slug_gic(cid, invite_msg_id=None):
                if invite_msg_id is not None or cache is None:
                    return InputGroupCallSlug(slug)
                return await _orig_gic(cid)

            bind.get_input_call = _slug_gic

        try:
            _orig_jp = engine._join_presentation

            async def _safe_jp(cid, join):
                try:
                    await _orig_jp(cid, join)
                except Exception as jp_err:
                    logger.debug(f"conf presentation skip: {jp_err}")

            engine._join_presentation = _safe_jp
        except Exception:
            pass

        cfg = CallConfig(conference=1, timeout=60)
        await engine.play(chat_id, _media_stream(stream_file), config=cfg)

        VC_CALLS[phone] = engine
        VC_CONF[phone] = {'slug': slug, 'chat_id': chat_id}
        VC_STREAM_META[phone] = {'voice_path': stream_file, 'duration': duration, 'started': time.time()}
        VC_STREAM_TASKS[phone] = asyncio.create_task(_wait_stream_end_conf(phone, duration, chat_id, slug))
        VC_LAST_ERROR.pop(phone, None)
        return True, "Streaming (conference)", False
    except Exception as e:
        err_txt = f"{type(e).__name__}: {str(e)[:100]}"
        VC_LAST_ERROR[phone] = err_txt
        logger.warning(f"CONFERENCE join fail {phone}: {err_txt}")
        try:
            eng2 = VC_CALLS.pop(phone, None) or engine
            if eng2 is not None:
                await _engine_leave(eng2, conf_chat_id=chat_id)
                try:
                    await eng2.stop()
                except Exception:
                    pass
        except Exception:
            pass
        VC_CONF.pop(phone, None)
        return False, f"Conference join fail: {err_txt}", False


async def _join_conference_with_mode(client, phone, slug: str, voice_path=None, report_chat=None):
    try:
        trigger_temp_online(phone, duration_seconds=300)
        ok, msg_, needs_start = await _start_conference_voice(client, phone, slug, voice_path)
        if ok:
            VC_MIC_STATUS[phone] = True
            return 1, "🎙️ Conference joined — streaming"
        return 0, msg_
    except Exception as e:
        logger.error(f"CONF_JOIN_FATAL ({phone}): {e}")
        return 0, f"Fatal: {str(e)[:80]}"


async def _vc_wait_and_join(client, phone, identifier, is_private, voice_path, invite_hash: Optional[str] = None):
    """VC start hone ka intezaar — live hote hi bina admin ke apne aap ghus jata hai.
    Har 10s check karta hai; ek hi engine reuse karta hai aur last error yaad rakhta hai."""
    tries = 0
    entity = VC_ENTITIES.get(phone)
    notify_fail = False
    while not SHUTDOWN and tries < VC_MONITOR_MAX_TRIES:
        tries += 1
        try:
            if VC_WAITING.get(phone) is not True:
                return
            if entity is None:
                ent, status = await _resolve_entity_any(client, identifier, is_private)
                if not ent or status != 'member':
                    await asyncio.sleep(VC_MONITOR_INTERVAL * 2)
                    continue
                entity = ent
                VC_ENTITIES[phone] = entity
            # call detection pe bharosa nahi — seedha join try karo (asli test yahi hai)
            ok, msg_, needs_start = await _start_pytgcalls_voice(client, phone, entity, voice_path, invite_hash=invite_hash)
            if ok:
                logger.info(f"AUTO-JOINED VC {phone}: {msg_}")
                VC_ENTITIES[phone] = entity
                VC_MIC_STATUS[phone] = True
                VC_WAITING.pop(phone, None)
                chat_id = VC_CONTROL_CHAT.get(phone)
                if chat_id:
                    try:
                        await bot.send_message(chat_id, f"✅ `{phone}` VC me auto-join ho gaya 🎙️")
                    except Exception:
                        pass
                return
            logger.warning(f"AUTO-JOIN retry {phone}: {msg_}")
            if not needs_start and not notify_fail:
                notify_fail = True
                chat_id = VC_CONTROL_CHAT.get(phone)
                if chat_id:
                    try:
                        await bot.send_message(chat_id, f"⚠️ `{phone}` VC join nahi hua — {msg_}\n(auto retry jaari hai)")
                    except Exception:
                        pass
            await asyncio.sleep(VC_MONITOR_INTERVAL)
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.warning(f"wait_and_join {phone}: {e}")
            await asyncio.sleep(VC_MONITOR_INTERVAL)


def _start_vc_monitor(client, phone, identifier, is_private, voice_path, report_chat=None, invite_hash: Optional[str] = None):
    old = VC_MONITORS.pop(phone, None)
    if old and not old.done():
        old.cancel()
    if report_chat:
        VC_CONTROL_CHAT[phone] = report_chat
    if invite_hash:
        VC_INVITE_HASH[phone] = invite_hash
    else:
        VC_INVITE_HASH.pop(phone, None)
    VC_WAITING[phone] = True
    VC_MONITORS[phone] = asyncio.create_task(_vc_wait_and_join(client, phone, identifier, is_private, voice_path, invite_hash))


async def _join_vc_with_mode(client, phone, identifier, is_private, mode="voice", voice_path=None, report_chat=None, invite_hash: Optional[str] = None):
    try:
        trigger_temp_online(phone, duration_seconds=300)
        if invite_hash:
            VC_INVITE_HASH[phone] = invite_hash
        else:
            VC_INVITE_HASH.pop(phone, None)
        entity, status = await _resolve_entity_any(client, identifier, is_private)
        if not entity:
            return 0, "Entity/group resolve nahi hua"
        if status == 'pending':
            # group me entry pending hai — monitor chalayenge, approve hote hi apne aap ghus jayega
            _start_vc_monitor(client, phone, identifier, is_private, voice_path, report_chat, invite_hash=invite_hash)
            return 2, "⏳ Group join pending (auto-retry ON)"
        VC_ENTITIES[phone] = entity

        ok, msg_, needs_start = await _start_pytgcalls_voice(client, phone, entity, voice_path, invite_hash=invite_hash)
        if ok:
            VC_ENTITIES[phone] = entity
            VC_MIC_STATUS[phone] = True
            return 1, "🎙️ Streaming voice"
        if needs_start:
            # VC abhi live nahi — jaise hi koi start karega, bina admin ke ghus jayega
            _start_vc_monitor(client, phone, identifier, is_private, voice_path, report_chat, invite_hash=invite_hash)
            return 2, "⏳ VC live nahi — auto-join ON"
        return 0, f"Stream fail: {msg_}"
    except Exception as e:
        logger.error(f"JOIN_VC_FATAL ({phone}): {e}")
        return 0, f"Fatal: {str(e)[:80]}"


async def execute_vc_join(event, raw_link: str, mode: str = "voice", voice_path: Optional[str] = None, count_limit: int = 0):
    chat_id = event.chat_id
    task_states[chat_id] = {'running': True, 'cancel': False}
    info = parse_vc_link_info(raw_link)
    if not info.get('ok'):
        task_states.pop(chat_id, None)
        await event.respond(f"❌ Invalid VC link: {info.get('error') or 'parse fail'}", buttons=get_cancel())
        return
    is_conference = info.get('kind') == 'conference'
    is_private = info['is_private']
    identifier = info['identifier']
    invite_hash = info.get('invite_hash')
    conf_slug = info.get('conference_slug')

    all_phones = list(active_clients.keys())
    if not all_phones:
        task_states.pop(chat_id, None)
        await event.respond("❌ No accounts!")
        return
    random.shuffle(all_phones)
    if count_limit and count_limit > 0:
        all_phones = all_phones[:count_limit]

    label = "📞 CONFERENCE PLAY" if is_conference else "🎙️ VOICE PLAY"
    extra = "\n📞 **Conference call link** mila — E2E conference join hoga." if is_conference else ("\n🔑 Call invite hash mila — bina admin ke join hoga (unmute allowed)" if invite_hash else "")
    msg = await event.respond(f"{label} — Starting on **{len(all_phones)}** accounts...{extra}", buttons=get_stop_button())
    success_count, fail_count, wait_count = 0, 0, 0
    log_lines = []

    for idx, phone in enumerate(all_phones, 1):
        if task_states.get(chat_id, {}).get('cancel'):
            break
        client = active_clients.get(phone)
        if not client:
            fail_count += 1
            log_lines.append(f"❌ {phone} -> Offline")
        else:
            if is_conference:
                status, reason = await _join_conference_with_mode(client, phone, conf_slug, voice_path=voice_path, report_chat=chat_id)
            else:
                status, reason = await _join_vc_with_mode(client, phone, identifier, is_private, mode=mode, voice_path=voice_path, report_chat=chat_id, invite_hash=invite_hash)
            if status == 1:
                success_count += 1
                log_lines.append(f"✅ {phone} -> {reason}")
            elif status == 2:
                wait_count += 1
                log_lines.append(f"⏳ {phone} -> {reason}")
            else:
                fail_count += 1
                log_lines.append(f"❌ {phone} -> {reason}")
        tail = "\n".join(log_lines[-8:])
        try:
            await msg.edit(f"{label} ({idx}/{len(all_phones)})\n{tail}\n\n🟢 {success_count} | ⏳ {wait_count} | 🔴 {fail_count}", buttons=get_stop_button())
        except Exception:
            pass
        await asyncio.sleep(0.3)

    task_states.pop(chat_id, None)
    summary = f"✅ **DONE!**\nMode: {label}\n🟢 Success: `{success_count}` | ⏳ Waiting(auto-join): `{wait_count}` | 🔴 Failed: `{fail_count}`"
    if log_lines:
        summary += "\n\n📋 **Details:**\n" + "\n".join(log_lines[-5:])
    await msg.edit(summary, buttons=None)
    await show_menu(event, event.sender_id)


async def _raw_leave_entity(client, entity):
    """Ek entity ke live call se seedha LeaveGroupCallRequest (admin-free, fast)."""
    try:
        call = await asyncio.wait_for(_get_active_call(client, entity), timeout=6)
    except Exception:
        call = None
    if not call:
        return False
    try:
        await asyncio.wait_for(client(LeaveGroupCallRequest(call=_as_input_call(call), source=0)), timeout=8)
        return True
    except Exception as e:
        logger.debug(f"raw leave fail: {e}")
        return False


async def _scan_and_leave_dialogs(client):
    """Fallback — jinke paas entity store nahi hai, unke recent chats me live call check."""
    n = 0
    try:
        dialogs = await asyncio.wait_for(client.get_dialogs(limit=10), timeout=8)
    except Exception:
        return 0
    for dialog in dialogs:
        try:
            ent = getattr(dialog, 'entity', None)
            if ent is None:
                continue
            if not hasattr(ent, 'megagroup') and not hasattr(ent, 'gigagroup'):
                continue
            full = await asyncio.wait_for(client(GetFullChannelRequest(ent)), timeout=5)
            call = getattr(getattr(full, 'full_chat', None), 'call', None)
            if call:
                await asyncio.wait_for(client(LeaveGroupCallRequest(call=_as_input_call(call), source=0)), timeout=8)
                n += 1
        except Exception:
            continue
    return n


async def execute_vc_leave(event):
    # 1) pehle sab monitors / stream tasks turant cancel (naye join na ho)
    for phone, task in list(VC_MONITORS.items()):
        task.cancel()
        VC_MONITORS.pop(phone, None)
    for phone, task in list(VC_STREAM_TASKS.items()):
        task.cancel()
        VC_STREAM_TASKS.pop(phone, None)
    VC_WAITING.clear()

    # 2) active engines ko turant leave + stop (parallel, isliye seconds me)
    calls = list(VC_CALLS.items())
    known_entities = dict(VC_ENTITIES)
    known_confs = dict(VC_CONF)
    VC_CONF.clear()
    VC_CALLS.clear()
    VC_STREAM_META.clear()
    VC_MIC_STATUS.clear()
    VC_LAST_ERROR.clear()
    VC_ENTITIES.clear()
    VC_INVITE_HASH.clear()

    left_count = 0

    async def _kill_engine(phone, engine):
        nonlocal left_count
        conf_meta = known_confs.get(phone)
        ent = known_entities.get(phone)
        if await _engine_leave(engine, entity=ent, conf_chat_id=(conf_meta or {}).get('chat_id')):
            left_count += 1
        try:
            await asyncio.wait_for(engine.stop(), timeout=6)
        except Exception:
            pass

    if calls:
        await asyncio.gather(*[_kill_engine(p, c) for p, c in calls], return_exceptions=True)

    # 3) raw-join / monitor wale accounts: known entity pe seedha LeaveGroupCallRequest
    tasks = []
    unknown_phones = []
    for phone, client in list(active_clients.items()):
        ent = known_entities.get(phone)
        conf_meta = known_confs.get(phone)
        if conf_meta:
            tasks.append(_conf_raw_leave(client, conf_meta.get('slug')))
        elif ent is not None:
            tasks.append(_raw_leave_entity(client, ent))
        else:
            unknown_phones.append((phone, client))

    scan_sem = asyncio.Semaphore(8)

    async def _scan(phone, client):
        async with scan_sem:
            n = await _scan_and_leave_dialogs(client)
            return n

    for phone, client in unknown_phones:
        tasks.append(_scan(phone, client))

    if tasks:
        try:
            results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=12)
            for r in results:
                if isinstance(r, bool) and r:
                    left_count += 1
                elif isinstance(r, int):
                    left_count += r
        except Exception:
            pass

    await event.respond(f"✅ LEFT ALL VOICE CHATS!\nTotal Left: {left_count}")
    await show_menu(event, event.sender_id)


# ================= CHECK VC PANEL =================
def build_check_vc_markup():
    buttons = []
    active = list(set(list(VC_MONITORS.keys()) + list(VC_CALLS.keys())))
    for phone in active[:20]:
        is_on = VC_MIC_STATUS.get(phone, False)
        mic_label = "🔇 MIC OFF" if is_on else "🎙️ MIC ON"
        buttons.append([
            Button.inline(f"📱 {phone}", b"noop"),
            Button.inline(mic_label, f"vc_toggle_{phone}".encode()),
            Button.inline("📢 VOICE", f"vc_sendvoice_{phone}".encode())
        ])
    buttons.append([Button.inline("🔊 PLAY DEFAULT VOICE ALL", b"vc_play_default_all")])
    buttons.append([Button.inline("🔄 REFRESH", b"check_vc")])
    buttons.append([Button.inline("🔙 BACK", b"back")])
    return buttons


def build_check_vc_text():
    active = list(set(list(VC_MONITORS.keys()) + list(VC_CALLS.keys())))
    if not active:
        return "🎙️ **CHECK VC**\n\n❌ Koi account active VC me nahi hai."
    lines = [f"🎙️ **CHECK VC** — {len(active)} accounts active\n━━━━━━━━━━━━━━━━"]
    for phone in active[:20]:
        mic = "🎙️ ON" if VC_MIC_STATUS.get(phone) else "🔇 OFF"
        stream = " • 🔊 STREAM" if phone in VC_CALLS else ""
        lines.append(f"• `{phone}` — Mic: {mic}{stream}")
        err = VC_LAST_ERROR.get(phone)
        if err:
            lines.append(f"   ⚠️ {err}")
    return "\n".join(lines)


async def _send_voice_to_vc(phone: str, file_path: str):
    client = active_clients.get(phone)
    entity = VC_ENTITIES.get(phone)
    if not client:
        return False, "Not in VC"
    conf_meta = VC_CONF.get(phone)
    if conf_meta:
        ok, msg_, needs_start = await _start_conference_voice(client, phone, conf_meta.get('slug'), file_path)
        if ok:
            VC_MIC_STATUS[phone] = True
            return True, "Streaming"
        return False, msg_
    if not entity:
        return False, "Not in VC"
    ok, msg_, needs_start = await _start_pytgcalls_voice(client, phone, entity, file_path)
    if ok:
        VC_MIC_STATUS[phone] = True
        return True, "Streaming"
    if needs_start:
        return False, "VC live nahi hai — pehle koi start kare"
    return False, msg_


# ================= ADMIN PANEL UI =================
def build_admin_panel_markup():
    maint_status = "🟢 ON" if MAINTENANCE_MODE else "🔴 OFF"
    acc_status = "🟢 ON" if ACCOUNT_REQUIREMENT_ON else "🔴 OFF"
    voice_status = "✅ SET" if os.path.exists(DEFAULT_VOICE_PATH) else "❌ NONE"
    return [
        [Button.inline("📢 BROADCAST", b"broadcast")],
        [Button.inline("📱 ACCOUNTS MANAGER", b"accounts_manager")],
        [Button.inline("📋 ACCOUNTS LIST", b"list_accounts")],
        [Button.inline("🎙️ CHECK VC", b"check_vc")],
        [Button.inline(f"🔊 DEFAULT VOICE: {voice_status}", b"set_default_voice")],
        [Button.inline(f"🛠️ MAINTENANCE: {maint_status}", b"toggle_maint")],
        [Button.inline(f"📱 ACCOUNT REQ: {acc_status}", b"toggle_acc_req")],
        [Button.inline("🚫 BAN USER", b"ban_user"), Button.inline("✅ UNBAN USER", b"unban_user")],
        [Button.inline("🎁 BYPASS USER", b"bypass_user"), Button.inline("❌ REMOVE BYPASS", b"unbypass_user")],
        [Button.inline("👑 ADMINS PANEL", b"admins_panel")],
        [Button.inline("🔙 BACK", b"back")]
    ]


# ================= MENU =================
async def show_menu(event, user_id, edit_msg=None):
    if user_id in BANNED_USERS:
        txt = "🚫 **YOU ARE BANNED**\nContact admin: @deenu_khan_1m"
        btns = [[Button.url("💬 CONTACT ADMIN", f"https://t.me/{ADMIN_USERNAME}")]]
        if edit_msg:
            try:
                await edit_msg.edit(txt, buttons=btns, parse_mode=None)
                return
            except Exception:
                try:
                    await edit_msg.delete()
                except Exception:
                    pass
        await event.respond(txt, buttons=btns, parse_mode=None)
        return

    if MAINTENANCE_MODE and not await is_admin(user_id):
        txt = "🛠️ **BOT UNDER MAINTENANCE**\nPlease wait, admin is working."
        if edit_msg:
            try:
                await edit_msg.edit(txt, parse_mode=None)
                return
            except Exception:
                try:
                    await edit_msg.delete()
                except Exception:
                    pass
        await event.respond(txt, parse_mode=None)
        return

    if not await check_user_access(user_id):
        user_acc_count = await get_user_active_accounts_count(user_id)
        denied_text = (
            f"⚠️ **ACCESS LOCKED** ⚠️\n"
            f"Minimum {MIN_ACCOUNTS_REQUIRED} accounts add karo (Abhi: {user_acc_count}/{MIN_ACCOUNTS_REQUIRED}) "
            f"ya Admin se paid access lo.\n❌ Account logout kiya toh access hat jayega!"
        )
        denied_buttons = [
            [Button.inline("➕ ADD ACCOUNT", b"add")],
            [Button.url("💬 CONTACT ADMIN TO BUY", f"https://t.me/{ADMIN_USERNAME}")]
        ]
        if edit_msg:
            try:
                await edit_msg.edit(denied_text, buttons=denied_buttons, parse_mode=None)
                return
            except Exception:
                try:
                    await edit_msg.delete()
                except Exception:
                    pass
        await event.respond(denied_text, buttons=denied_buttons, parse_mode=None)
        return

    menu_caption = (
        f"⚡ **TELEGRAM BOT MANAGER** ⚡\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Accounts : {len(active_clients)}\n"
        f"📈 Joins    : {await get_today_joins()}\n"
        f"🎙️ VCs      : {len(VC_MONITORS) + len(VC_CALLS)}\n"
        f"⏱️ Uptime   : {get_uptime()}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Select an action below:"
    )

    if await is_admin(user_id):
        buttons = [
            [Button.inline("➕ ADD ACCOUNT", b"add")],
            [Button.inline("🚀 JOIN CHANNEL", b"join"), Button.inline("📤 LEAVE CHAT", b"leave")],
            [Button.inline("🎙️ JOIN VC", b"join_vc"), Button.inline("🔴 LEAVE VC", b"leave_vc")],
            [Button.inline("🎙️ CHECK VC", b"check_vc")],
            [Button.inline("⚡ REACT + VIEW", b"react_view"), Button.inline("💥 MULTI REACT", b"multi_react")],
            [Button.inline("💬 DM SENDER", b"dm_sender"), Button.inline("👁️ VIEWS MENU", b"views_menu")],
            [Button.inline("🛠️ ADMIN PANEL", b"admin_panel")],
            [Button.inline("📊 STATISTICS", b"stats")]
        ]
    else:
        buttons = [
            [Button.inline("➕ ADD ACCOUNT", b"add")],
            [Button.inline("🚀 JOIN CHANNEL", b"join"), Button.inline("📤 LEAVE CHAT", b"leave")],
            [Button.inline("🎙️ JOIN VC", b"join_vc"), Button.inline("🔴 LEAVE VC", b"leave_vc")],
            [Button.inline("🎙️ CHECK VC", b"check_vc")],
            [Button.inline("⚡ REACT + VIEW", b"react_view"), Button.inline("💥 MULTI REACT", b"multi_react")],
            [Button.inline("💬 DM SENDER", b"dm_sender"), Button.inline("👁️ VIEWS MENU", b"views_menu")],
            [Button.inline("📋 ACCOUNTS LIST", b"list_accounts")]
        ]

    if edit_msg:
        try:
            await edit_msg.edit(menu_caption, buttons=buttons, parse_mode=None)
            return
        except MessageNotModifiedError:
            return
        except Exception:
            try:
                await edit_msg.delete()
            except Exception:
                pass
            await event.respond(menu_caption, buttons=buttons, parse_mode=None)
            return

    await event.respond(menu_caption, buttons=buttons, parse_mode=None)


# ================= OTHER ENGINES =================
async def execute_broadcast(event, broadcast_text):
    chat_id = event.chat_id
    task_states[chat_id] = {'running': True, 'cancel': False}
    msg = await event.respond(f"📢 **BROADCAST STARTED...**\nTotal: `{len(IN_MEMORY_BOT_USERS)}`", buttons=get_stop_button())
    sent, failed = 0, 0
    for idx, target_chat_id in enumerate(list(IN_MEMORY_BOT_USERS), 1):
        if task_states.get(chat_id, {}).get('cancel'):
            break
        try:
            await bot.send_message(target_chat_id, broadcast_text)
            sent += 1
        except Exception:
            failed += 1
        if idx % 5 == 0 or idx == len(IN_MEMORY_BOT_USERS):
            try:
                await msg.edit(f"📢 **BROADCAST ({idx}/{len(IN_MEMORY_BOT_USERS)})**\n🟢 Sent: `{sent}` | 🔴 Failed: `{failed}`", buttons=get_stop_button())
            except Exception:
                pass
        await asyncio.sleep(0.1)
    task_states.pop(chat_id, None)
    await msg.edit(f"✅ **BROADCAST DONE!**\n🟢 Sent: `{sent}` | 🔴 Failed: `{failed}`", buttons=None)
    await show_menu(event, event.sender_id)


async def _resolve_dm_peer(client, user_id, username=None):
    """Har account apne session se target resolve kare (username pehle, phir id) —
    pehle seedha id bhejne se zyadatar accounts 'Cannot find entity' pe fail ho jaate the."""
    if username:
        name = str(username).lstrip("@").strip()
        if name:
            for c in (name, f"@{name}"):
                try:
                    return await client.get_input_entity(c)
                except Exception:
                    pass
            try:
                return await client.get_entity(name)
            except Exception:
                pass
    if user_id:
        try:
            return await client.get_input_entity(int(user_id))
        except Exception:
            pass
        try:
            return await client.get_entity(int(user_id))
        except Exception:
            pass
    return None


def _short_err(e) -> str:
    t = type(e).__name__
    s = str(e).replace("\n", " ").strip()
    if s:
        return f"{t}: {s[:45]}"
    return t


async def execute_mass_dm(event, target_user, dm_text, total_messages=0, accounts_limit=0, target_username=None):
    """total_messages = kul kitne message bhejne hain; accounts_limit = kitne IDs se (0 = ALL).
    Message sab selected IDs me barabar baant diye jaate hain."""
    chat_id = event.chat_id
    task_states[chat_id] = {'running': True, 'cancel': False}
    all_phones = list(active_clients.keys())
    if not all_phones:
        task_states.pop(chat_id, None)
        await event.respond("❌ No accounts!")
        return
    random.shuffle(all_phones)
    selected_phones = all_phones[:accounts_limit] if (accounts_limit and accounts_limit > 0) else all_phones
    total_msgs = int(total_messages) if (total_messages and int(total_messages) > 0) else len(selected_phones)
    per_account = max(1, (total_msgs + len(selected_phones) - 1) // len(selected_phones))

    target_label = f"@{str(target_username).lstrip('@')}" if target_username else str(target_user)
    msg = await event.respond(
        f"💬 **DM SENDING...**\n🎯 Target: `{target_label}`\n"
        f"👥 IDs: `{len(selected_phones)}` | 📨 Messages: `{total_msgs}` | per ID: `{per_account}`",
        buttons=get_stop_button()
    )
    success_count, fail_count, sent_total = 0, 0, 0
    remaining = total_msgs
    log_lines = []

    for idx, phone in enumerate(selected_phones, 1):
        if remaining <= 0:
            break
        if task_states.get(chat_id, {}).get('cancel'):
            break
        client = active_clients.get(phone)
        if not client:
            fail_count += 1
            log_lines.append(f"❌ {phone} -> Offline")
        else:
            peer = await _resolve_dm_peer(client, target_user, target_username)
            if peer is None:
                fail_count += 1
                log_lines.append(f"❌ {phone} -> target resolve nahi hua")
            else:
                trigger_temp_online(phone, duration_seconds=90)
                sent_this = 0
                err_this = False
                for _ in range(min(per_account, remaining)):
                    if task_states.get(chat_id, {}).get('cancel'):
                        break
                    try:
                        await client.send_message(peer, dm_text)
                        sent_this += 1
                        sent_total += 1
                        remaining -= 1
                    except FloodWaitError as fe:
                        err_this = True
                        log_lines.append(f"⚠️ {phone} -> FloodWait {fe.seconds}s")
                        await asyncio.sleep(min(int(fe.seconds), 60))
                        break
                    except Exception as e:
                        err_this = True
                        log_lines.append(f"❌ {phone} -> {_short_err(e)}")
                        break
                    if remaining > 0:
                        await asyncio.sleep(random.uniform(0.5, 1.2))
                if sent_this > 0:
                    success_count += 1
                    log_lines.append(f"✅ {phone} -> {sent_this} msg sent")
                    await log_activity(phone, "DM_SEND", target_user, "Success")
                elif err_this:
                    fail_count += 1
        tail = "\n".join(log_lines[-8:])
        try:
            await msg.edit(f"💬 **DM ({idx}/{len(selected_phones)})**\n{tail}\n\n🟢 IDs: {success_count} | 📨 Sent: {sent_total}/{total_msgs} | 🔴 Fail: {fail_count}", buttons=get_stop_button())
        except Exception:
            pass
        if await interruptible_sleep(random.uniform(0.5, 1.2), chat_id):
            break
        if remaining <= 0:
            break

    task_states.pop(chat_id, None)
    summary = f"✅ **DM DONE!**\n📨 Sent: `{sent_total}` / `{total_msgs}`\n🟢 IDs used: `{success_count}` | 🔴 Failed: `{fail_count}`"
    if log_lines:
        summary += "\n\n📋 **Details:**\n" + "\n".join(log_lines[-6:])
    await msg.edit(summary, buttons=None)
    await show_menu(event, event.sender_id)


async def execute_join(event, task_data, count_limit):
    chat_id = event.chat_id
    task_states[chat_id] = {'running': True, 'cancel': False}
    links_data = task_data['links_data']
    delay = task_data['delay']
    all_phones = list(active_clients.keys())
    random.shuffle(all_phones)
    selected = all_phones[:count_limit]
    msg = await event.respond(f"🚀 **JOIN STARTED** — `{len(selected)}` accounts", buttons=get_stop_button())
    success, failed, already = 0, 0, 0
    log_lines = []
    total_steps = len(links_data) * len(selected)
    step = 0
    for link_info in links_data:
        if task_states.get(chat_id, {}).get('cancel'):
            break
        ltype, target = link_info['type'], link_info['target']
        for phone in selected:
            if task_states.get(chat_id, {}).get('cancel'):
                break
            step += 1
            client = active_clients.get(phone)
            if not client:
                failed += 1
                log_lines.append(f"❌ {phone} -> Offline")
            else:
                try:
                    if ltype == 'public':
                        await client(JoinChannelRequest(target))
                    else:
                        await client(ImportChatInviteRequest(target))
                    success += 1
                    log_lines.append(f"✅ {phone} -> Joined")
                    await log_activity(phone, 'JOIN', target, 'Success')
                except UserAlreadyParticipantError:
                    already += 1
                    success += 1
                    log_lines.append(f"ℹ️ {phone} -> Already")
                except Exception:
                    failed += 1
                    log_lines.append(f"❌ {phone} -> Fail")
            tail = "\n".join(log_lines[-6:])
            try:
                await msg.edit(f"🚀 **JOINING ({step}/{total_steps})**\n{tail}\n\n🟢 {success} | 🔴 {failed}", buttons=get_stop_button())
            except Exception:
                pass
            await asyncio.sleep(delay)
    task_states.pop(chat_id, None)
    await msg.edit(f"✅ **JOIN COMPLETE!**\n🟢 Success: `{success-already}` | ℹ️ Already: `{already}` | 🔴 Failed: `{failed}`", buttons=None)
    await show_menu(event, event.sender_id)


async def execute_leave_specific(event, link):
    link_type, target = parse_target(link)
    count = 0
    for phone, client in list(active_clients.items()):
        try:
            entity = await client.get_entity(target if link_type == 'public' else link)
            if not await is_client_admin(client, entity):
                if link_type == 'public':
                    await client(LeaveChannelRequest(target))
                else:
                    await client.delete_dialog(entity)
                count += 1
        except Exception:
            pass
    await event.respond(f"✅ Left from {count} accounts.")
    await show_menu(event, event.sender_id)


async def execute_leave_all(event):
    total = 0
    for phone, client in list(active_clients.items()):
        async for dialog in client.iter_dialogs():
            if dialog.is_channel or dialog.is_group:
                try:
                    if not await is_client_admin(client, dialog.entity):
                        await client.delete_dialog(dialog.entity)
                        total += 1
                except Exception:
                    pass
    await event.respond(f"✅ Left from {total} chats across accounts.")
    await show_menu(event, event.sender_id)


async def execute_react_view(event, task_data, count_limit):
    chat_id = event.chat_id
    task_states[chat_id] = {'running': True, 'cancel': False}
    links_data, emoji, speed = task_data['links_data'], task_data['emoji'], task_data['speed']
    accounts = list(active_clients.keys())[:count_limit]
    msg = await event.respond(f"⚡ **REACT & VIEW RUNNING...**", buttons=get_stop_button())
    success = 0
    for link_info in links_data:
        peer, msg_id = await resolve_post_peer(link_info['link'], link_info['type'], link_info['target'])
        if not peer:
            continue
        for phone in accounts:
            if task_states.get(chat_id, {}).get('cancel'):
                break
            client = active_clients.get(phone)
            if not client:
                continue
            try:
                await send_reaction_normal(client, peer, msg_id, emoji)
                await view_post(client, peer, msg_id)
                success += 1
                try:
                    await msg.edit(f"⚡ **REACTING...**\nSuccess: `{success}`", buttons=get_stop_button())
                except Exception:
                    pass
            except Exception:
                pass
            await asyncio.sleep(speed)
    task_states.pop(chat_id, None)
    await msg.edit(f"✅ REACT & VIEW COMPLETE! Success: {success}", buttons=None)
    await show_menu(event, event.sender_id)


async def execute_multi_react_view(event, task_data, count_limit):
    chat_id = event.chat_id
    task_states[chat_id] = {'running': True, 'cancel': False}
    links_data, emojis, speed = task_data['links_data'], task_data['emojis'], task_data['speed']
    accounts = list(active_clients.keys())[:count_limit]
    msg = await event.respond(f"💥 **MULTI-REACT RUNNING...**", buttons=get_stop_button())
    success = 0
    for link_info in links_data:
        peer, msg_id = await resolve_post_peer(link_info['link'], link_info['type'], link_info['target'])
        if not peer:
            continue
        for phone in accounts:
            if task_states.get(chat_id, {}).get('cancel'):
                break
            client = active_clients.get(phone)
            if not client:
                continue
            try:
                for emoji in emojis:
                    await send_reaction_normal(client, peer, msg_id, emoji)
                    await asyncio.sleep(0.1)
                await view_post(client, peer, msg_id)
                success += 1
                try:
                    await msg.edit(f"💥 **MULTI-REACTING...**\nSuccess: `{success}`", buttons=get_stop_button())
                except Exception:
                    pass
            except Exception:
                pass
            await asyncio.sleep(speed)
    task_states.pop(chat_id, None)
    await msg.edit(f"✅ MULTI-REACT COMPLETE! Success: {success}", buttons=None)
    await show_menu(event, event.sender_id)


async def execute_views(event, post_link, count_limit):
    public_match = re.search(r"t\.me/([a-zA-Z0-9_]+)/(\d+)", post_link)
    if not public_match:
        return await event.respond("❌ Invalid link!")
    channel_username, message_id = public_match.group(1), int(public_match.group(2))
    selected = list(active_clients.keys())[:count_limit]
    msg = await event.respond(f"👁️ **SENDING VIEWS...**", buttons=get_stop_button())
    success = 0
    for phone in selected:
        client = active_clients.get(phone)
        if not client:
            continue
        try:
            entity = await client.get_entity(channel_username)
            await client.get_messages(entity, ids=message_id)
            success += 1
            try:
                await msg.edit(f"👁️ **SENDING VIEWS...**\nDone: `{success}`", buttons=get_stop_button())
            except Exception:
                pass
        except Exception:
            pass
        await asyncio.sleep(0.2)
    await msg.edit(f"✅ VIEWS SENT! Success: {success}", buttons=None)
    await show_menu(event, event.sender_id)


async def execute_views_batch(event, links_text):
    links = [l.strip() for l in links_text.strip().splitlines() if l.strip()]
    msg = await event.respond(f"👁️ **BATCH VIEWS...**", buttons=get_stop_button())
    total_views = 0
    for link in links:
        m = re.search(r"t\.me/([a-zA-Z0-9_]+)/(\d+)", link)
        if not m:
            continue
        chan, mid = m.group(1), int(m.group(2))
        for phone, client in list(active_clients.items()):
            try:
                entity = await client.get_entity(chan)
                await client.get_messages(entity, ids=mid)
                total_views += 1
            except Exception:
                pass
    await msg.edit(f"✅ BATCH VIEWS COMPLETE! Total Views: {total_views}", buttons=None)
    await show_menu(event, event.sender_id)


def get_qty_buttons():
    return [
        [Button.inline("10", b"qty_10"), Button.inline("50", b"qty_50")],
        [Button.inline("100", b"qty_100"), Button.inline("ALL", b"qty_all")],
        [Button.inline("✏️ CUSTOM", b"qty_custom")],
        [Button.inline("🔙 BACK", b"back")]
    ]


def get_dm_qty_buttons():
    return [
        [Button.inline("10", b"dm_qty_10"), Button.inline("50", b"dm_qty_50")],
        [Button.inline("100", b"dm_qty_100"), Button.inline("ALL", b"dm_qty_all")],
        [Button.inline("✏️ CUSTOM", b"dm_qty_custom")],
        [Button.inline("🔙 BACK", b"back")]
    ]


def get_vc_qty_buttons():
    return [
        [Button.inline("10", b"vc_qty_10"), Button.inline("50", b"vc_qty_50")],
        [Button.inline("100", b"vc_qty_100"), Button.inline("ALL", b"vc_qty_all")],
        [Button.inline("✏️ CUSTOM", b"vc_qty_custom")],
        [Button.inline("🔙 BACK", b"back")]
    ]


def get_dm_total_buttons():
    return [
        [Button.inline("10", b"dm_total_10"), Button.inline("50", b"dm_total_50")],
        [Button.inline("100", b"dm_total_100"), Button.inline("500", b"dm_total_500")],
        [Button.inline("✏️ CUSTOM", b"dm_total_custom")],
        [Button.inline("🔙 BACK", b"back")]
    ]


def get_dm_ids_buttons():
    return [
        [Button.inline("1 ID", b"dm_ids_1"), Button.inline("10 ID", b"dm_ids_10")],
        [Button.inline("50 ID", b"dm_ids_50"), Button.inline("ALL", b"dm_ids_all")],
        [Button.inline("✏️ CUSTOM", b"dm_ids_custom")],
        [Button.inline("🔙 BACK", b"back")]
    ]


def get_views_qty_buttons():
    return [
        [Button.inline("10", b"views_qty_10"), Button.inline("50", b"views_qty_50")],
        [Button.inline("100", b"views_qty_100"), Button.inline("ALL", b"views_qty_all")],
        [Button.inline("✏️ CUSTOM", b"views_qty_custom")],
        [Button.inline("🔙 BACK", b"back")]
    ]


async def get_account_info(client, phone):
    try:
        me = await client.get_me()
        full = await client(GetFullUserRequest(me.id))
        about = full.full_user.about or "(empty)"
        username = f"@{me.username}" if me.username else "(none)"
        has_2fa = False
        try:
            pwd = await client(GetPasswordRequest())
            has_2fa = bool(getattr(pwd, 'has_password', False))
        except Exception:
            pass
        return {
            'phone': phone, 'user_id': me.id,
            'name': f"{me.first_name or ''} {me.last_name or ''}".strip(),
            'username': username, 'bio': about, 'has_2fa': has_2fa
        }
    except Exception as e:
        return {'phone': phone, 'error': str(e)}


# ================= BOT INIT =================
if os.path.exists('bot_session.session'):
    try:
        os.remove('bot_session.session')
    except Exception:
        pass

bot = TelegramClient('bot_session', API_ID, API_HASH)
bot.parse_mode = None


@bot.on(events.NewMessage(incoming=True))
async def track_all_bot_users(event):
    if event.is_private:
        IN_MEMORY_BOT_USERS.add(event.chat_id)


@bot.on(events.NewMessage(pattern='/start'))
async def start_cmd(event):
    user_id = event.sender_id
    IN_MEMORY_BOT_USERS.add(event.chat_id)
    task_states.pop(event.chat_id, None)
    msg = await event.respond("😁")
    for em in ["😁😁", "😁😁😁", "😁😁", "😁"]:
        await asyncio.sleep(0.25)
        try:
            await msg.edit(em)
        except Exception:
            pass
    try:
        await msg.delete()
    except Exception:
        pass
    await show_menu(event, user_id)


# ================= CALLBACK =================
@bot.on(events.CallbackQuery)
async def callback(event):
    global MAINTENANCE_MODE, ACCOUNT_REQUIREMENT_ON
    user_id = event.sender_id
    data = event.data
    data_str = data.decode() if isinstance(data, bytes) else str(data)

    if data_str == "noop":
        await event.answer(); return

    if data_str == "force_stop":
        if event.chat_id in task_states:
            task_states[event.chat_id]['cancel'] = True
            await event.answer("🛑 Stopping...", alert=True)
        else:
            await event.answer()
        return

    if data_str == "back":
        task_states.pop(event.chat_id, None)
        try:
            await event.answer()
        except Exception:
            pass
        msg = await event.get_message()
        await show_menu(event, user_id, edit_msg=msg)
        return

    await event.answer()

    # ===== CHECK VC =====
    if data_str == "check_vc":
        if not await is_admin(user_id) and not await check_user_access(user_id):
            return
        await event.edit(build_check_vc_text(), buttons=build_check_vc_markup())
        return

    if data_str.startswith("vc_toggle_"):
        phone = data_str.replace("vc_toggle_", "")
        if phone not in VC_MONITORS and phone not in VC_CALLS:
            await event.answer("Account VC me nahi hai!", alert=True); return
        new_state = not VC_MIC_STATUS.get(phone, False)
        VC_MIC_STATUS[phone] = new_state
        client = active_clients.get(phone)
        entity = VC_ENTITIES.get(phone)
        conf_meta = VC_CONF.get(phone)
        if conf_meta and client:
            try:
                eng = VC_CALLS.get(phone)
                if eng is not None:
                    try:
                        if new_state:
                            await eng.unmute(conf_meta.get('chat_id'))
                        else:
                            await eng.mute(conf_meta.get('chat_id'))
                    except Exception:
                        pass
                else:
                    try:
                        me = await client.get_input_entity('me')
                        await client(JoinGroupCallRequest(
                            call=InputGroupCallSlug(conf_meta.get('slug')),
                            join_as=me, muted=not new_state, video_stopped=True,
                            params=_random_call_params()
                        ))
                    except Exception as e:
                        await event.answer(f"❌ {e}", alert=True); return
            except Exception as e:
                await event.answer(f"❌ {e}", alert=True); return
        elif client and entity and phone not in VC_CALLS:
            try:
                await _do_join_vc(client, entity, muted=not new_state, invite_hash=VC_INVITE_HASH.get(phone))
            except Exception as e:
                await event.answer(f"❌ {e}", alert=True); return
        await event.edit(build_check_vc_text(), buttons=build_check_vc_markup())
        return

    if data_str.startswith("vc_sendvoice_"):
        phone = data_str.replace("vc_sendvoice_", "")
        if phone not in VC_MONITORS and phone not in VC_CALLS:
            await event.answer("Account VC me nahi hai!", alert=True); return
        if not os.path.exists(DEFAULT_VOICE_PATH):
            await event.answer("❌ Pehle Admin Panel me DEFAULT VOICE set karo!", alert=True); return
        ok, msg_ = await _send_voice_to_vc(phone, DEFAULT_VOICE_PATH)
        await event.answer(f"{'✅ ' + msg_ if ok else '❌ ' + msg_}", alert=True)
        await event.edit(build_check_vc_text(), buttons=build_check_vc_markup())
        return

    if data_str == "vc_play_default_all":
        if not os.path.exists(DEFAULT_VOICE_PATH):
            await event.answer("❌ Default voice set nahi hai!", alert=True); return
        count = 0
        for phone in list(set(list(VC_MONITORS.keys()) + list(VC_CALLS.keys()))):
            ok, _ = await _send_voice_to_vc(phone, DEFAULT_VOICE_PATH)
            if ok: count += 1
            await asyncio.sleep(0.2)
        await event.answer(f"✅ Sent to {count} accounts", alert=True)
        await event.edit(build_check_vc_text(), buttons=build_check_vc_markup())
        return

    # ===== ADMIN PANEL =====
    if data_str == "admin_panel":
        if not await is_admin(user_id):
            return await event.respond("❌ Admin only!")
        await event.edit("🛠️ **ADMIN PANEL**", buttons=build_admin_panel_markup())
        return

    if data_str == "toggle_maint":
        if not await is_admin(user_id): return
        MAINTENANCE_MODE = not MAINTENANCE_MODE
        status = "🟢 ON" if MAINTENANCE_MODE else "🔴 OFF"
        await event.edit(f"🛠️ **ADMIN PANEL**\n\nMaintenance: **{status}**", buttons=build_admin_panel_markup())
        return

    if data_str == "toggle_acc_req":
        if not await is_admin(user_id): return
        ACCOUNT_REQUIREMENT_ON = not ACCOUNT_REQUIREMENT_ON
        status = "🟢 ON" if ACCOUNT_REQUIREMENT_ON else "🔴 OFF"
        await event.edit(f"🛠️ **ADMIN PANEL**\n\nAccount Requirement: **{status}**", buttons=build_admin_panel_markup())
        return

    if data_str == "set_default_voice":
        if not await is_admin(user_id): return
        task_states[event.chat_id] = {'type': 'set_default_voice', 'step': 'wait'}
        await event.edit("🔊 **SET DEFAULT VOICE**\n\nSend any voice note / audio file:", buttons=get_cancel())
        return

    # ===== BROADCAST =====
    if data_str == "broadcast":
        if not await is_admin(user_id):
            return await event.respond("❌ Admin only!")
        task_states[event.chat_id] = {'type': 'broadcast', 'step': 'text'}
        await event.edit("📢 **BROADCAST PANEL**\nSend message text:", buttons=get_cancel())
        return

    # ===== ADD ACCOUNT =====
    if data_str == "add":
        await event.edit("➕ ADD ACCOUNT", buttons=[
            [Button.inline("📱 PHONE", b"add_phone")],
            [Button.inline("🔑 SESSION", b"add_string")],
            [Button.inline("🔙 BACK", b"back")]
        ])
        return

    if data_str == "add_phone":
        task_states[event.chat_id] = {'type': 'login', 'step': 'phone'}
        await event.edit("📱 Send phone number with country code (e.g. +91xxxxxxxxxx):", buttons=get_cancel())
        return

    if data_str == "add_string":
        task_states[event.chat_id] = {'type': 'login', 'step': 'string'}
        await event.edit("🔑 Send Telethon session string:", buttons=get_cancel())
        return

    # ===== JOIN =====
    if data_str == "join":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        if not active_clients:
            return await event.respond("❌ No accounts!")
        task_states[event.chat_id] = {'type': 'join', 'step': 'link'}
        await event.edit("🔗 Send links (one per line):", buttons=get_cancel())
        return

    # ===== DM =====
    if data_str == "dm_sender":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        if not active_clients:
            return await event.respond("❌ No accounts!")
        task_states[event.chat_id] = {'type': 'mass_dm', 'step': 'user'}
        await event.edit("💬 **DM SENDING**\n\nSend target **User ID** or **Username**:", buttons=get_cancel())
        return

    if data_str == "dm_total_custom":
        if event.chat_id in task_states:
            task_states[event.chat_id]['step'] = 'dm_total_custom'
            await event.edit("✏️ **Kitna message bhejna hai?** Custom number likho:", buttons=get_cancel())
        return

    if data_str.startswith("dm_total_"):
        st = task_states.get(event.chat_id)
        if not st:
            return
        qty = data_str.replace("dm_total_", "")
        total_msgs = len(active_clients) if qty == "all" else int(qty)
        st['dm_total'] = total_msgs
        st['step'] = 'dm_ids'
        await event.edit(
            f"✏️ **Kitne IDs (accounts) se bhejna hai?**\n\n📨 Total messages: `{total_msgs}`",
            buttons=get_dm_ids_buttons()
        )
        return

    if data_str == "dm_ids_custom":
        if event.chat_id in task_states:
            task_states[event.chat_id]['step'] = 'dm_ids_custom'
            await event.edit("✏️ **Kitne IDs se?** Custom number likho:", buttons=get_cancel())
        return

    if data_str.startswith("dm_ids_"):
        st = task_states.get(event.chat_id)
        if not st:
            return
        qty = data_str.replace("dm_ids_", "")
        ids_count = len(active_clients) if qty == "all" else int(qty)
        total_msgs = st.get('dm_total', 0)
        await event.delete()
        if st.get('target_user') or st.get('target_username'):
            await execute_mass_dm(
                event, st.get('target_user'), st.get('dm_text'),
                total_msgs, ids_count, st.get('target_username')
            )
        return

    if data_str == "dm_qty_custom":
        if event.chat_id in task_states:
            task_states[event.chat_id]['step'] = 'custom_qty'
            await event.edit("✏️ Enter custom number:", buttons=get_cancel())
        return

    if data_str.startswith("dm_qty_"):
        qty = data_str.replace("dm_qty_", "")
        count = len(active_clients) if qty == "all" else int(qty)
        st = task_states.get(event.chat_id, {})
        await event.delete()
        if st.get('target_user') or st.get('target_username'):
            await execute_mass_dm(
                event, st.get('target_user'), st.get('dm_text'),
                count, 0, st.get('target_username')
            )
        return

    # ===== VC JOIN =====
    if data_str == "join_vc":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        if not active_clients:
            return await event.respond("❌ No accounts!")
        task_states[event.chat_id] = {'type': 'vc_join', 'step': 'link'}
        await event.edit(
            "🎙️ **Send Voice Chat Link or Call Link**\n\n"
            "✅ Group / channel link (public ya private):\n"
            "`t.me/groupname`  •  `t.me/+invitehash`\n\n"
            "✅ **Call link (voice chat invite)** — ye bhi chalega:\n"
            "`t.me/groupname?videochat=...`\n"
            "`t.me/groupname?voicechat=...`\n"
            "`t.me/+invitehash?videochat=...`\n\n"
            "✅ **Conference call link (E2E):**\n"
            "`t.me/call/<slug>`\n\n"
            "Call link me invite hash hota hai — usse accounts bina admin ke join ho jayenge.\n"
            "Conference link me accounts join karke voice play karenge.",
            buttons=get_cancel()
        )
        return

    if data_str == "leave_vc":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        await event.edit("🎙️ Leaving all voice chats...")
        await execute_vc_leave(event)
        return

    # ===== VOICE MODE =====
    if data_str == "vc_mode_voice":
        if event.chat_id in task_states:
            task_states[event.chat_id]['mode'] = 'voice'
            task_states[event.chat_id]['step'] = 'voice_choice'
            has_default = os.path.exists(DEFAULT_VOICE_PATH)
            btns = []
            if has_default:
                btns.append([Button.inline("🔊 DEFAULT VOICE USE KARO", b"vc_use_default_voice")])
            btns.append([Button.inline("📤 APNA VOICE / SONG BHEJO", b"vc_my_voice")])
            btns.append([Button.inline("🔙 BACK", b"back")])
            txt = "🎙️ **VOICE PLAY MODE**\n\n"
            txt += "🔊 Default voice available hai!\n" if has_default else "⚠️ Default voice set nahi hai.\n"
            txt += "\nKya karna hai?"
            await event.edit(txt, buttons=btns)
        return

    if data_str == "vc_my_voice":
        if event.chat_id in task_states:
            task_states[event.chat_id]['step'] = 'voice_msg'
            await event.edit("📤 **Send your song / voice note:**\n\nBot usko sabhi accounts pe VC me play karega. Koi size limit nahi.", buttons=get_cancel())
        return

    if data_str == "vc_use_default_voice":
        if event.chat_id in task_states:
            task_states[event.chat_id]['voice_path'] = DEFAULT_VOICE_PATH
            task_states[event.chat_id]['step'] = 'vc_qty'
            await event.edit(
                "🔊 **Default voice selected**\n\n👥 **Kitne accounts VC me jayenge?**",
                buttons=get_vc_qty_buttons()
            )
        return

    if data_str == "vc_qty_custom":
        if event.chat_id in task_states:
            task_states[event.chat_id]['step'] = 'vc_qty_custom'
            await event.edit("✏️ **Kitne accounts?** Custom number likho:", buttons=get_cancel())
        return

    if data_str.startswith("vc_qty_"):
        st = task_states.get(event.chat_id)
        if not st:
            return
        qty = data_str.replace("vc_qty_", "")
        count = len(active_clients) if qty == "all" else int(qty)
        vpath = st.get('voice_path')
        link = st.get('vc_link')
        if not link or not vpath:
            return await event.answer("Link/voice missing — JOIN VC se dobara shuru karo", alert=True)
        await event.delete()
        await execute_vc_join(event, link, mode='voice', voice_path=vpath, count_limit=count)
        task_states.pop(event.chat_id, None)
        return

    # ===== REACT / VIEW =====
    if data_str == "react_view":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        if not active_clients:
            return await event.respond("❌ No accounts!")
        task_states[event.chat_id] = {'type': 'react_view', 'step': 'link'}
        await event.edit("🔗 Send post link(s):", buttons=get_cancel())
        return

    if data_str == "multi_react":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        if not active_clients:
            return await event.respond("❌ No accounts!")
        task_states[event.chat_id] = {'type': 'multi_react', 'step': 'link'}
        await event.edit("🔗 Send post link(s):", buttons=get_cancel())
        return

    # ===== VIEWS =====
    if data_str == "views_menu":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        await event.edit("👁️ VIEWS OPTIONS", buttons=[
            [Button.inline("👁️ SINGLE POST", b"views_single")],
            [Button.inline("📚 BATCH POSTS", b"views_batch")],
            [Button.inline("🔙 BACK", b"back")]
        ])
        return

    if data_str == "views_single":
        task_states[event.chat_id] = {'type': 'views', 'subtype': 'single', 'step': 'link'}
        await event.edit("🔗 Send Telegram post link:", buttons=get_cancel())
        return

    if data_str == "views_batch":
        task_states[event.chat_id] = {'type': 'views', 'subtype': 'batch', 'step': 'links'}
        await event.edit("📚 Send multiple post links:", buttons=get_cancel())
        return

    if data_str == "views_qty_custom":
        if event.chat_id in task_states:
            task_states[event.chat_id]['step'] = 'custom_qty'
            await event.edit("✏️ Enter custom number:", buttons=get_cancel())
        return

    if data_str.startswith("views_qty_"):
        qty = data_str.replace("views_qty_", "")
        count = len(active_clients) if qty == "all" else int(qty)
        st = task_states.get(event.chat_id, {})
        await event.delete()
        if st.get('post_link'):
            await execute_views(event, st['post_link'], count)
        return

    # ===== QTY =====
    if data_str == "qty_custom":
        if event.chat_id in task_states:
            task_states[event.chat_id]['step'] = 'custom_qty'
            await event.edit("✏️ Enter custom number:", buttons=get_cancel())
        return

    if data_str.startswith("qty_"):
        state = task_states.get(event.chat_id)
        if not state:
            return
        qty = data_str.split("_")[1]
        count = len(active_clients) if qty == "all" else int(qty)
        await event.delete()
        if state['type'] == 'join':
            await execute_join(event, state, count)
        elif state['type'] == 'react_view':
            await execute_react_view(event, state, count)
        elif state['type'] == 'multi_react':
            await execute_multi_react_view(event, state, count)
        return

    # ===== LEAVE =====
    if data_str == "leave":
        if not await check_user_access(user_id):
            await show_menu(event, user_id, edit_msg=await event.get_message()); return
        await event.edit("📤 LEAVE CHAT", buttons=[
            [Button.inline("📥 LEAVE ONE", b"leave_specific")],
            [Button.inline("🚨 LEAVE ALL", b"leave_all")],
            [Button.inline("🔙 BACK", b"back")]
        ])
        return

    if data_str == "leave_specific":
        task_states[event.chat_id] = {'type': 'leave_specific', 'step': 'link'}
        await event.edit("📤 Send channel link:", buttons=get_cancel())
        return

    if data_str == "leave_all":
        await event.edit("⚠️ Leave ALL channels?", buttons=[
            [Button.inline("✅ CONFIRM", b"exec_leave_all")],
            [Button.inline("❌ CANCEL", b"back")]
        ])
        return

    if data_str == "exec_leave_all":
        await event.edit("⚠️ Processing...")
        await execute_leave_all(event)
        return

    # ===== LIST ACCOUNTS =====
    if data_str == "list_accounts":
        sessions = await get_all_sessions()
        if not sessions:
            await event.edit("📋 No accounts found.", buttons=[[Button.inline("🔙 BACK", b"back")]])
            return
        msg = "📋 SAVED ACCOUNTS\n━━━━━━━━━━━━━━━━\n"
        for i, (phone, _) in enumerate(sessions.items(), 1):
            status = "🟢" if phone in active_clients else "🔴"
            msg += f"{i}. {status} {phone}\n"
        back_btn = [[Button.inline("🔙 BACK", b"admin_panel")]] if await is_admin(user_id) else [[Button.inline("🔙 BACK", b"back")]]
        await event.edit(msg, buttons=back_btn)
        return

    # ===== STATS =====
    if data_str == "stats":
        msg = (
            f"📊 STATISTICS\n"
            f"◎ Accounts: {len(active_clients)}\n"
            f"◎ Today Joins: {await get_today_joins()}\n"
            f"◎ Uptime: {get_uptime()}\n"
            f"◎ Admins: {len(ADMIN_USERS)}\n"
            f"◎ Banned: {len(BANNED_USERS)}\n"
            f"◎ Bypass: {len(ACCOUNT_BYPASS_USERS)}"
        )
        await event.edit(msg, buttons=[[Button.inline("🔙 BACK", b"back")]])
        return

    # ===== ACCOUNTS MANAGER =====
    if data_str == "accounts_manager":
        if not await is_admin(user_id):
            return await event.respond("❌ Admin only!")
        if not active_clients:
            return await event.respond("❌ No accounts!")
        buttons = []
        for phone in list(active_clients.keys()):
            buttons.append([Button.inline(f"📱 {phone}", f"acc_view_{phone}".encode())])
        buttons.append([Button.inline("🔙 BACK", b"admin_panel")])
        await event.edit("📱 **ACCOUNT MANAGER**\nSelect account:", buttons=buttons)
        return

    if data_str.startswith("acc_view_"):
        if not await is_admin(user_id): return
        phone = data_str.replace("acc_view_", "")
        client = active_clients.get(phone)
        if not client:
            return await event.answer("Offline!", alert=True)
        info = await get_account_info(client, phone)
        if 'error' in info:
            return await event.edit(f"❌ Error: {info['error']}", buttons=[[Button.inline("🔙 BACK", b"accounts_manager")]])
        txt = (
            f"📱 **ACCOUNT: {phone}**\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"👤 Name: {info['name']}\n"
            f"🆔 ID: `{info['user_id']}`\n"
            f"🔗 Username: {info['username']}\n"
            f"📝 Bio: {info['bio']}\n"
            f"🔐 2FA: {'✅ ON' if info['has_2fa'] else '❌ OFF'}"
        )
        buttons = [
            [Button.inline("📝 CHANGE BIO", f"acc_bio_{phone}".encode())],
            [Button.inline("👤 CHANGE NAME", f"acc_name_{phone}".encode())],
            [Button.inline("🔐 SET 2FA", f"acc_2fa_{phone}".encode())],
            [Button.inline("🔓 REMOVE 2FA", f"acc_2fa_rm_{phone}".encode())],
            [Button.inline("📩 SEND OTP", f"acc_otp_{phone}".encode())],
            [Button.inline("🔑 GET SESSION", f"acc_sess_{phone}".encode())],
            [Button.inline("🔙 BACK", b"accounts_manager")]
        ]
        await event.edit(txt, buttons=buttons)
        return

    if data_str.startswith("acc_bio_"):
        if not await is_admin(user_id): return
        phone = data_str.replace("acc_bio_", "")
        task_states[event.chat_id] = {'type': 'acc_mgr', 'action': 'bio', 'phone': phone}
        await event.edit(f"📝 Send new bio for {phone}:", buttons=get_cancel())
        return

    if data_str.startswith("acc_name_"):
        if not await is_admin(user_id): return
        phone = data_str.replace("acc_name_", "")
        task_states[event.chat_id] = {'type': 'acc_mgr', 'action': 'name', 'phone': phone}
        await event.edit(f"👤 Send new name for {phone}:", buttons=get_cancel())
        return

    if data_str.startswith("acc_2fa_rm_"):
        if not await is_admin(user_id): return
        phone = data_str.replace("acc_2fa_rm_", "")
        task_states[event.chat_id] = {'type': 'acc_mgr', 'action': '2fa_rm', 'phone': phone}
        await event.edit(f"🔓 Send CURRENT 2FA password for {phone}:", buttons=get_cancel())
        return

    if data_str.startswith("acc_2fa_"):
        if not await is_admin(user_id): return
        phone = data_str.replace("acc_2fa_", "")
        task_states[event.chat_id] = {'type': 'acc_mgr', 'action': '2fa_set', 'phone': phone}
        await event.edit(f"🔐 Send NEW 2FA password for {phone}:", buttons=get_cancel())
        return

    if data_str.startswith("acc_otp_"):
        if not await is_admin(user_id): return
        phone = data_str.replace("acc_otp_", "")
        client = active_clients.get(phone)
        if not client:
            return await event.answer("Offline!", alert=True)
        try:
            await client.send_code_request(phone, force_sms=True)
            await event.answer("✅ OTP sent!", alert=True)
        except Exception as e:
            await event.answer(f"❌ {e}", alert=True)
        return

    if data_str.startswith("acc_sess_"):
        if not await is_admin(user_id): return
        phone = data_str.replace("acc_sess_", "")
        client = active_clients.get(phone)
        if not client:
            return await event.answer("Offline!", alert=True)
        await event.respond(f"🔑 **Session ({phone}):**\n`{client.session.save()}`", parse_mode=None)
        return

    # ===== BAN / UNBAN / BYPASS =====
    if data_str == "ban_user":
        if not await is_admin(user_id): return
        task_states[event.chat_id] = {'type': 'ban_manage', 'action': 'ban'}
        await event.edit("🚫 Send User ID or Username to BAN:", buttons=get_cancel())
        return

    if data_str == "unban_user":
        if not await is_admin(user_id): return
        task_states[event.chat_id] = {'type': 'ban_manage', 'action': 'unban'}
        await event.edit("✅ Send User ID or Username to UNBAN:", buttons=get_cancel())
        return

    if data_str == "bypass_user":
        if not await is_admin(user_id): return
        task_states[event.chat_id] = {'type': 'bypass_manage', 'action': 'add'}
        await event.edit("🎁 Send User ID or Username to BYPASS:", buttons=get_cancel())
        return

    if data_str == "unbypass_user":
        if not await is_admin(user_id): return
        task_states[event.chat_id] = {'type': 'bypass_manage', 'action': 'remove'}
        await event.edit("❌ Send User ID or Username to REMOVE bypass:", buttons=get_cancel())
        return

    # ===== ADMINS PANEL =====
    if data_str == "admins_panel":
        if not await is_owner(user_id):
            return await event.respond("❌ Owner only!")
        buttons = [
            [Button.inline("➕ ADD ADMIN", b"add_admin")],
            [Button.inline("➖ REMOVE ADMIN", b"rm_admin")],
            [Button.inline("📋 LIST ADMINS", b"list_admins")],
            [Button.inline("🔙 BACK", b"admin_panel")]
        ]
        await event.edit("👑 **ADMIN MANAGEMENT**", buttons=buttons)
        return

    if data_str == "add_admin":
        if not await is_owner(user_id): return
        task_states[event.chat_id] = {'type': 'admin_mgr', 'action': 'add'}
        await event.edit("👤 Send User ID or Username to ADD Admin:", buttons=get_cancel())
        return

    if data_str == "rm_admin":
        if not await is_owner(user_id): return
        task_states[event.chat_id] = {'type': 'admin_mgr', 'action': 'remove'}
        await event.edit("👤 Send User ID or Username to REMOVE Admin:", buttons=get_cancel())
        return

    if data_str == "list_admins":
        if not await is_owner(user_id): return
        lines = ["👑 **OWNERS:**"] + [f"  • `{oid}`" for oid in IN_MEMORY_OWNERS]
        lines.append("\n🛡️ **ADMINS:**")
        lines += [f"  • `{aid}`" for aid in ADMIN_USERS] if ADMIN_USERS else ["  (none)"]
        await event.edit("\n".join(lines), buttons=[[Button.inline("🔙 BACK", b"admins_panel")]])
        return


# ================= MESSAGE HANDLER =================
@bot.on(events.NewMessage)
async def message_handler(event):
    user_id = event.sender_id
    chat_id = event.chat_id
    if chat_id not in task_states:
        return
    state = task_states[chat_id]
    if state.get('running'):
        return
    text = event.raw_text.strip() if event.raw_text else ""

    # === DEFAULT VOICE SAVE (NO LIMIT) ===
    if state.get('type') == 'set_default_voice' and state.get('step') == 'wait':
        if not event.media:
            return await event.respond("⚠️ Voice note / audio file bhejo!", buttons=get_cancel())
        try:
            path = await event.download_media(file=DEFAULT_VOICE_PATH)
            conv = convert_to_opus_ogg(path)
            if conv != path and os.path.exists(conv):
                try:
                    shutil.copy(conv, DEFAULT_VOICE_PATH)
                except Exception:
                    pass
            await event.respond("✅ Default voice saved & converted!")
        except Exception as e:
            await event.respond(f"❌ Failed to save voice: {e}")
        task_states.pop(chat_id, None)
        await show_menu(event, user_id)
        return

    if state.get('type') == 'broadcast':
        if state['step'] == 'text':
            await execute_broadcast(event, text)
        return

    if state.get('step') == 'custom_qty':
        if not text.isdigit() or int(text) <= 0:
            return await event.respond("⚠️ Valid positive number daalo:", buttons=get_cancel())
        count = int(text)
        ttype = state.get('type')
        if ttype == 'join':
            await execute_join(event, state, count)
        elif ttype == 'mass_dm':
            await execute_mass_dm(event, state.get('target_user'), state.get('dm_text'), count, 0, state.get('target_username'))
        elif ttype == 'vc_join':
            await execute_vc_join(event, state.get('vc_link'), mode='voice', voice_path=state.get('voice_path'), count_limit=count)
            task_states.pop(chat_id, None)
        elif ttype == 'react_view':
            await execute_react_view(event, state, count)
        elif ttype == 'multi_react':
            await execute_multi_react_view(event, state, count)
        elif ttype == 'views':
            await execute_views(event, state.get('post_link'), count)
        return

    if state.get('step') == 'vc_qty_custom':
        if not text.isdigit() or int(text) <= 0:
            return await event.respond("⚠️ Valid positive number daalo:", buttons=get_cancel())
        await execute_vc_join(event, state.get('vc_link'), mode='voice', voice_path=state.get('voice_path'), count_limit=int(text))
        task_states.pop(chat_id, None)
        return

    if state.get('step') == 'dm_total_custom':
        if not text.isdigit() or int(text) <= 0:
            return await event.respond("⚠️ Valid positive number daalo:", buttons=get_cancel())
        state['dm_total'] = int(text)
        state['step'] = 'dm_ids'
        await event.respond(
            f"👥 **Kitne IDs (accounts) se bhejna hai?**\n\n📨 Total messages: `{state['dm_total']}`",
            buttons=get_dm_ids_buttons()
        )
        return

    if state.get('step') == 'dm_ids_custom':
        if not text.isdigit() or int(text) <= 0:
            return await event.respond("⚠️ Valid positive number daalo:", buttons=get_cancel())
        await execute_mass_dm(
            event, state.get('target_user'), state.get('dm_text'),
            state.get('dm_total', 0), int(text), state.get('target_username')
        )
        return

    if state.get('type') == 'mass_dm':
        if state['step'] == 'user':
            uid, uname, title = await resolve_user(bot, text)
            if not uid:
                return await event.respond("⚠️ User not found! Send valid username or ID:", buttons=get_cancel())
            state['target_user'] = uid
            state['target_username'] = (uname or "").lstrip("@") or None
            state['step'] = 'text'
            await event.respond(f"✅ Target: **{title}**\n\n💬 **Ab message likho jo bhejna hai:**", buttons=get_cancel())
        elif state['step'] == 'text':
            if not text:
                return await event.respond("⚠️ Message khali hai, kuch likho:", buttons=get_cancel())
            state['dm_text'] = text
            state['step'] = 'dm_total'
            await event.respond(
                "✏️ **Kitna message bhejna hai?** (total)",
                buttons=get_dm_total_buttons()
            )
        elif state['step'] == 'dm_total':
            if text.isdigit() and int(text) > 0:
                state['dm_total'] = int(text)
                state['step'] = 'dm_ids'
                await event.respond(
                    f"👥 **Kitne IDs (accounts) se bhejna hai?**\n\n📨 Total messages: `{state['dm_total']}`",
                    buttons=get_dm_ids_buttons()
                )
            else:
                await event.respond("✏️ Neeche buttons se choose karo ya number likho:", buttons=get_dm_total_buttons())
        elif state['step'] == 'dm_ids':
            if text.isdigit() and int(text) > 0:
                await execute_mass_dm(
                    event, state.get('target_user'), state.get('dm_text'),
                    state.get('dm_total', 0), int(text), state.get('target_username')
                )
            else:
                await event.respond("👥 Neeche buttons se IDs count choose karo ya number likho:", buttons=get_dm_ids_buttons())
        return

    if state.get('type') == 'ban_manage':
        uid, _, title = await resolve_user(bot, text)
        if not uid:
            return await event.respond("⚠️ User not found!", buttons=get_cancel())
        if state['action'] == 'ban':
            BANNED_USERS.add(uid)
            await event.respond(f"🚫 Banned: {title} (`{uid}`)")
        else:
            BANNED_USERS.discard(uid)
            await event.respond(f"✅ Unbanned: {title} (`{uid}`)")
        task_states.pop(chat_id, None)
        await show_menu(event, user_id)
        return

    if state.get('type') == 'bypass_manage':
        uid, _, title = await resolve_user(bot, text)
        if not uid:
            return await event.respond("⚠️ User not found!", buttons=get_cancel())
        if state['action'] == 'add':
            ACCOUNT_BYPASS_USERS.add(uid)
            await event.respond(f"🎁 Bypass added: {title} (`{uid}`)")
        else:
            ACCOUNT_BYPASS_USERS.discard(uid)
            await event.respond(f"❌ Bypass removed: {title} (`{uid}`)")
        task_states.pop(chat_id, None)
        await show_menu(event, user_id)
        return

    if state.get('type') == 'admin_mgr':
        uid, _, title = await resolve_user(bot, text)
        if not uid:
            return await event.respond("⚠️ User not found!", buttons=get_cancel())
        if state['action'] == 'add':
            if uid in IN_MEMORY_OWNERS:
                await event.respond("⚠️ Already owner!")
            else:
                ADMIN_USERS.add(uid)
                await event.respond(f"✅ Admin added: {title} (`{uid}`)")
        else:
            if uid in IN_MEMORY_OWNERS:
                await event.respond("⚠️ Owner ko remove nahi kar sakte!")
            else:
                ADMIN_USERS.discard(uid)
                await event.respond(f"❌ Admin removed: {title} (`{uid}`)")
        task_states.pop(chat_id, None)
        await show_menu(event, user_id)
        return

    if state.get('type') == 'acc_mgr':
        phone = state['phone']
        client = active_clients.get(phone)
        if not client:
            await event.respond("❌ Account offline!", buttons=get_cancel())
            task_states.pop(chat_id, None)
            return
        action = state['action']
        try:
            if action == 'bio':
                await client(UpdateProfileRequest(about=text))
                await event.respond(f"✅ Bio updated for {phone}")
            elif action == 'name':
                parts = text.split(' ', 1)
                await client(UpdateProfileRequest(first_name=parts[0], last_name=parts[1] if len(parts) > 1 else ""))
                await event.respond(f"✅ Name updated for {phone}")
            elif action == '2fa_set':
                pwd_info = await client(GetPasswordRequest())
                if getattr(pwd_info, 'has_password', False):
                    await event.respond("⚠️ 2FA already set! Pehle REMOVE karo.")
                else:
                    await client.edit_2fa(new_password=text)
                    await event.respond(f"✅ 2FA set for {phone}")
            elif action == '2fa_rm':
                try:
                    await client.edit_2fa(current_password=text, new_password=None)
                    await event.respond(f"✅ 2FA removed for {phone}")
                except PasswordHashInvalidError:
                    await event.respond("❌ Galat password!")
        except Exception as e:
            await event.respond(f"❌ Error: {e}")
        task_states.pop(chat_id, None)
        await show_menu(event, user_id)
        return

    if state.get('type') == 'login':
        if state['step'] == 'phone':
            phone = text.replace(" ", "")
            client = TelegramClient(StringSession(), API_ID, API_HASH)
            await client.connect()
            try:
                send = await client.send_code_request(phone, force_sms=True)
                state.update({'client': client, 'phone': phone, 'hash': send.phone_code_hash, 'step': 'otp'})
                await event.respond(f"📩 OTP sent to {phone}. Enter code:", buttons=get_cancel())
            except FloodWaitError as e:
                await event.respond(f"⚠️ FloodWait: {e.seconds} sec wait karo phir try karo.", buttons=get_cancel())
            except Exception as e:
                await event.respond(f"❌ Error: {e}", buttons=get_cancel())
        elif state['step'] == 'otp':
            try:
                await state['client'].sign_in(phone=state['phone'], code=text, phone_code_hash=state['hash'])
                await add_session(state['phone'], state['client'].session.save(), user_id=user_id)
                active_clients[state['phone']] = state['client']
                asyncio.create_task(keep_alive(state['client'], state['phone']))
                task_states.pop(chat_id, None)
                await event.respond(f"✅ Added: {state['phone']}")
                await show_menu(event, user_id)
            except SessionPasswordNeededError:
                state['step'] = '2fa'
                await event.respond("🔐 Enter 2FA password:", buttons=get_cancel())
            except Exception as e:
                await event.respond(f"❌ Failed: {e}", buttons=get_cancel())
        elif state['step'] == '2fa':
            try:
                await state['client'].sign_in(password=text)
                await add_session(state['phone'], state['client'].session.save(), user_id=user_id)
                active_clients[state['phone']] = state['client']
                asyncio.create_task(keep_alive(state['client'], state['phone']))
                task_states.pop(chat_id, None)
                await event.respond(f"✅ Added: {state['phone']}")
                await show_menu(event, user_id)
            except Exception as e:
                await event.respond(f"❌ Wrong password: {e}", buttons=get_cancel())
        elif state['step'] == 'string':
            try:
                client = TelegramClient(StringSession(text), API_ID, API_HASH)
                await client.connect()
                me = await client.get_me()
                phone = f"+{me.phone}" if me.phone else f"id_{me.id}"
                await add_session(phone, client.session.save(), user_id=user_id)
                active_clients[phone] = client
                asyncio.create_task(keep_alive(client, phone))
                task_states.pop(chat_id, None)
                await event.respond(f"✅ Added: {phone}")
                await show_menu(event, user_id)
            except Exception as e:
                await event.respond(f"❌ Invalid session: {e}", buttons=get_cancel())

    elif state.get('type') == 'join':
        if state['step'] == 'link':
            links = text.strip().splitlines()
            valid = [{'link': l, 'type': parse_target(l)[0], 'target': parse_target(l)[1]} for l in links if parse_target(l)[0]]
            if not valid:
                return await event.respond("❌ No valid links!", buttons=get_cancel())
            state['links_data'] = valid
            state['step'] = 'delay'
            await event.respond("⏱️ Enter delay (seconds):", buttons=get_cancel())
        elif state['step'] == 'delay':
            state['delay'] = int(text) if text.isdigit() else 1
            state['step'] = 'qty'
            await event.respond("Select quantity:", buttons=get_qty_buttons())

    elif state.get('type') == 'vc_join':
        if state['step'] == 'link':
            info = parse_vc_link_info(text.strip())
            if not info.get('ok'):
                return await event.respond(
                    f"❌ Link samajh nahi aaya: {info.get('error') or 'invalid'}\n\n"
                    "Voice chat link ya call link bhejo, jaise:\n`t.me/groupname` ya `t.me/groupname?videochat=...`",
                    buttons=get_cancel()
                )
            state['vc_link'] = text.strip()
            state['vc_invite_hash'] = info.get('invite_hash')
            state['vc_conference_slug'] = info.get('conference_slug') if info.get('kind') == 'conference' else None
            state['step'] = 'mode'
            hash_note = "\n🔑 **Call link detect hua** — invite hash mila, accounts bina admin ke join honge." if info.get('invite_hash') else (
                "\n🔑 **Call link (bina hash)** — normal join hoga." if ('videochat' in text.lower() or 'voicechat' in text.lower() or 'livestream' in text.lower()) else ""
            )
            if info.get('kind') == 'conference':
                hash_note = "\n📞 **Conference call link (t.me/call/...)** detect hua — accounts conference me join karke voice play karenge."
            await event.respond(
                f"🎙️ **VOICE PLAY** — link set ✅{hash_note}\n\nSong / voice note bhejo, sabhi accounts pe play hoga.",
                buttons=[[Button.inline("🎙️ VOICE PLAY", b"vc_mode_voice")], [Button.inline("🔙 BACK", b"back")]]
            )
        elif state['step'] == 'voice_msg':
            if not event.media:
                return await event.respond("⚠️ Song / voice note bhejo!", buttons=get_cancel())
            try:
                _ext = ".ogg"
                try:
                    if getattr(event, 'file', None) and getattr(event.file, 'ext', None):
                        _ext = event.file.ext
                except Exception:
                    _ext = ".ogg"
                vpath = await event.download_media(file=f"{VOICE_FOLDER}/voice_{chat_id}_{int(time.time())}{_ext}")
                if not vpath or os.path.getsize(vpath) == 0:
                    return await event.respond("⚠️ Voice file empty!", buttons=get_cancel())
                state['voice_path'] = vpath
                logger.info(f"Downloaded voice: {vpath} ({os.path.getsize(vpath)} bytes)")
            except Exception as e:
                return await event.respond(f"❌ Download fail: {e}", buttons=get_cancel())
            state['step'] = 'vc_qty'
            await event.respond(
                "🔊 Voice mil gaya!\n\n👥 **Kitne accounts VC me jayenge?**",
                buttons=get_vc_qty_buttons()
            )
            return
        elif state['step'] == 'vc_qty':
            if text.isdigit() and int(text) > 0:
                await execute_vc_join(event, state.get('vc_link'), mode='voice', voice_path=state.get('voice_path'), count_limit=int(text))
                task_states.pop(chat_id, None)
                return
            return await event.respond("👥 Neeche buttons me se quantity choose karo:", buttons=get_vc_qty_buttons())

    elif state.get('type') in ('react_view', 'multi_react'):
        if state['step'] == 'link':
            links = text.strip().splitlines()
            state['links_data'] = [{'link': l, 'type': parse_target(l)[0], 'target': parse_target(l)[1]} for l in links if parse_target(l)[0]]
            state['step'] = 'emoji'
            await event.respond("Enter emoji / emojis:", buttons=get_cancel())
        elif state['step'] == 'emoji':
            if state['type'] == 'react_view':
                state['emoji'] = text.strip()
            else:
                state['emojis'] = [e.strip() for e in text.split(',') if e.strip()]
            state['step'] = 'speed'
            await event.respond("⏱️ Enter delay:", buttons=get_cancel())
        elif state['step'] == 'speed':
            state['speed'] = float(text) if text.replace('.', '', 1).isdigit() else 0.5
            state['step'] = 'qty'
            await event.respond("Select quantity:", buttons=get_qty_buttons())

    elif state.get('type') == 'views':
        if state.get('subtype') == 'single' and state['step'] == 'link':
            state['post_link'] = text.strip()
            state['step'] = 'qty'
            await event.respond("Select quantity:", buttons=get_views_qty_buttons())
        elif state.get('subtype') == 'batch' and state['step'] == 'links':
            await execute_views_batch(event, text)

    elif state.get('type') == 'leave_specific' and state['step'] == 'link':
        await execute_leave_specific(event, text)


# ================= MAIN =================
async def main():
    print("=" * 60)
    print("🤖 BOT READY (ADMIN-FREE VC + FULL VOICE + AUTO FFMPEG)")
    print("=" * 60)
    await start_saved_clients()
    print(f"✅ Active Accounts: {len(active_clients)}")
    print(f"🔊 PyTgCalls: {'AVAILABLE' if PYTGCALLS_AVAILABLE else 'NOT INSTALLED'}")
    print(f"🎬 FFmpeg: {'✅ ' + FFMPEG_PATH if FFMPEG_PATH else '❌ NOT FOUND'}")
    try:
        await bot.start(bot_token=BOT_TOKEN)
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds)
        await bot.start(bot_token=BOT_TOKEN)
    print("🚀 Bot is online!")
    await bot.run_until_disconnected()


if __name__ == '__main__':
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.ensure_future(main())
        else:
            loop.run_until_complete(main())
    except RuntimeError:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Bot stopped.")
    except Exception as e:
        logger.error(f"Fatal: {e}")