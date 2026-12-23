# -*- coding: utf-8 -*-
"""
KAMMY License Server | سيرفر التراخيص والاشتراكات
FastAPI + SQLite — خفيف وسريع ويعمل على Render.com مجاناً.
نظام كروت الاشتراك: فلة تولّد كودات ← المستخدم يدخل الكود ← يتفعّل 30 يوم.
"""

import os
import secrets
import string
import json
import base64
import urllib.request
import urllib.error
from datetime import datetime, timedelta

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import APIKeyHeader
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import sqlite3

# ─── الإعدادات ───
DB_PATH = os.environ.get("KAMMY_DB", "kammy_licenses.db")
ADMIN_TOKEN = os.environ.get("KAMMY_ADMIN_TOKEN", "folla-admin-2024")
SUB_DAYS = 30          # مدة الاشتراك بالأيام
PRICE_ILS = 50         # السعر بالشيكل

# ─── الحفظ الدائم للداتابيزة (GitHub) ───
# Render المجاني بيمسح ملفات القرص عند النهوض من السكون —
# فبنحفظ نسخة من الداتابيزة بالمستودع بعد كل عملية، وبنسترجعها عند الإقلاع.
GH_TOKEN = os.environ.get("KAMMY_GITHUB_TOKEN", "")
GH_REPO = os.environ.get("KAMMY_GITHUB_REPO",
                         "kammy-store/kammy-data")   # مستودع خاص (داتابيزة!)
GH_DB_FILE = "data/kammy_licenses.db"

app = FastAPI(title="KAMMY License Server", version="1.0.0")
# السماح لصفحة التجربة/الموقع بالاتصال بالـ API (cross-origin)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
api_key_header = APIKeyHeader(name="X-Admin-Token", auto_error=False)


def get_db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db():
    con = get_db()
    con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT UNIQUE NOT NULL,
            phone TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            is_used INTEGER DEFAULT 0,
            used_by_device TEXT,
            activated_at TEXT,
            expires_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            code_id INTEGER NOT NULL REFERENCES codes(id),
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            is_active INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS recoveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            code TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER DEFAULT 0,
            attempts INTEGER DEFAULT 0
        );
    """)
    con.commit()
    con.close()


init_db()


# ─── الحفظ الدائم للداتابيزة على GitHub ───
def _gh_headers(content_type: str | None = None) -> dict:
    h = {"Authorization": f"Bearer {GH_TOKEN}",
         "Accept": "application/vnd.github+json",
         "User-Agent": "kammy-server"}
    if content_type:
        h["Content-Type"] = content_type
    return h


def gh_backup_db() -> bool:
    """حفظ الداتابيزة بالمستودع بعد كل عملية تغيير —
    تضل موجودة حتى لو Render مسح القرص عند النهوض."""
    if not GH_TOKEN:
        return False
    try:
        with open(DB_PATH, "rb") as f:
            raw = f.read()
        if len(raw) < 100:
            return False
        url = (f"https://api.github.com/repos/{GH_REPO}"
               f"/contents/{GH_DB_FILE}")
        sha = None
        try:
            req = urllib.request.Request(url, headers=_gh_headers())
            with urllib.request.urlopen(req, timeout=20) as r:
                sha = json.load(r).get("sha")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        body = {"message": "kammy db backup",
                "content": base64.b64encode(raw).decode()}
        if sha:
            body["sha"] = sha
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(),
            headers=_gh_headers("application/json"), method="PUT")
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
        print("[backup] db saved to github")
        return True
    except Exception as ex:
        # فشل الحفظ ما بيوقف الخدمة — الكودات المولّدة تضل بالقرص الحالي
        print(f"[backup] FAILED: {ex}")
        return False


def gh_restore_db() -> None:
    """استرجاع الداتابيزة من المستودع عند الإقلاع إذا المحلية ممسوحة."""
    if not GH_TOKEN:
        return
    try:
        con = sqlite3.connect(DB_PATH)
        n = con.execute("SELECT COUNT(*) FROM codes").fetchone()[0]
        con.close()
        if n > 0:
            return   # المحلية فيها بيانات — ما نمسحها أبداً
        url = (f"https://api.github.com/repos/{GH_REPO}"
               f"/contents/{GH_DB_FILE}")
        req = urllib.request.Request(url, headers=_gh_headers())
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        raw = base64.b64decode(data.get("content", ""))
        if not raw.startswith(b"SQLite format 3"):
            print("[restore] repo file is not a sqlite db — skipped")
            return
        tmp = DB_PATH + ".restore"
        with open(tmp, "wb") as f:
            f.write(raw)
        con = sqlite3.connect(tmp)
        n = con.execute("SELECT COUNT(*) FROM codes").fetchone()[0]
        con.close()
        if n == 0:
            os.remove(tmp)
            return
        os.replace(tmp, DB_PATH)
        print(f"[restore] db restored from github ({n} codes)")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print("[restore] no backup in repo yet")
        else:
            print(f"[restore] FAILED: {e}")
    except Exception as ex:
        print(f"[restore] FAILED: {ex}")


# الداتابيزة المحلية فاضية بالتشغيل الأول ← نسترجع آخر نسخة محفوظة
gh_restore_db()
# بعد الاسترجاع: نتأكد أن كل الجداول موجودة — النسخة المحفوظة ممكن
# تكون أقدم من آخر تحديث، init_db يضيف الناقص فقط (بلا لمس البيانات)
init_db()


# ─── نماذج الطلبات ───
class ActivateRequest(BaseModel):
    code: str
    device_id: str
    phone: str = ""


class CheckRequest(BaseModel):
    device_id: str


class GenerateRequest(BaseModel):
    count: int = 10


class RevokeRequest(BaseModel):
    code: str


class RecoverRequest(BaseModel):
    username: str


class RecoverCheckRequest(BaseModel):
    username: str
    code: str


# ─── دوال مساعدة ───
def generate_code() -> str:
    """توليد كود بصيغة KAMMY-XXXX-XXXX."""
    chars = string.ascii_uppercase + string.digits
    part = lambda: "".join(secrets.choice(chars) for _ in range(4))
    return f"KAMMY-{part()}-{part()}"


def verify_admin(token: str = Depends(api_key_header)):
    if token != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid admin token")


# ─── API endpoints ───

@app.post("/api/generate-codes")
async def generate_codes(req: GenerateRequest,
                         admin: str = Depends(verify_admin)):
    """لوحة الإدارة: توليد كودات اشتراك."""
    con = get_db()
    codes = []
    for _ in range(min(req.count, 500)):
        code = generate_code()
        try:
            con.execute(
                "INSERT INTO codes (code, created_at) VALUES (?, ?)",
                (code, datetime.now().isoformat()))
            codes.append(code)
        except sqlite3.IntegrityError:
            continue
    con.commit()
    con.close()
    gh_backup_db()   # حفظ دائم بعد التوليد
    return {"ok": True, "codes": codes, "count": len(codes)}


@app.post("/api/activate")
async def activate(req: ActivateRequest):
    """المستخدم يدخل الكود ← يتفعّل اشتراكه 30 يوم."""
    code = req.code.strip().upper()
    device = req.device_id.strip()

    if not code or not device:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "missing_fields"})

    con = get_db()

    # 1) الكود موجود؟
    row = con.execute(
        "SELECT * FROM codes WHERE code = ?", (code,)).fetchone()
    if row is None:
        con.close()
        return JSONResponse(
            status_code=404,
            content={"ok": False, "error": "invalid_code"})

    # 2) الكود مستعمل من جهاز تاني؟
    if row["is_used"] and row["used_by_device"] != device:
        con.close()
        return JSONResponse(
            status_code=409,
            content={"ok": False, "error": "code_already_used"})

    # 3) نفس الجهاز والكود مستعمل = تجديد (لو منتهي)
    now = datetime.now()
    if row["is_used"] and row["used_by_device"] == device:
        # تجديد: نفس الكود يمدد من تاريخ الانتهاء الحالي
        old_expiry = datetime.fromisoformat(row["expires_at"])
        start = max(now, old_expiry)
        end = start + timedelta(days=SUB_DAYS)
    else:
        # تفعيل جديد
        start = now
        end = now + timedelta(days=SUB_DAYS)

    # 4) تسجيل / تحديث المستخدم
    user = con.execute(
        "SELECT * FROM users WHERE device_id = ?",
        (device,)).fetchone()
    if user is None:
        con.execute(
            "INSERT INTO users (device_id, phone, created_at) "
            "VALUES (?, ?, ?)",
            (device, req.phone, now.isoformat()))
        user = con.execute(
            "SELECT * FROM users WHERE device_id = ?",
            (device,)).fetchone()

    # 5) تحديث الكود
    con.execute(
        "UPDATE codes SET is_used=1, used_by_device=?, "
        "activated_at=?, expires_at=? WHERE id=?",
        (device, now.isoformat(), end.isoformat(), row["id"]))

    # 6) تسجيل الاشتراك
    con.execute(
        "INSERT INTO subscriptions (user_id, code_id, start_date, "
        "end_date, is_active) VALUES (?, ?, ?, ?, 1)",
        (user["id"], row["id"], start.isoformat(),
         end.isoformat()))
    # إيقاف الاشتراكات القديمة
    con.execute(
        "UPDATE subscriptions SET is_active=0 "
        "WHERE user_id=? AND end_date < ?",
        (user["id"], now.isoformat()))

    con.commit()
    con.close()
    gh_backup_db()   # حفظ دائم بعد التفعيل (يمنع فقدان الاشتراك)

    return {
        "ok": True,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "days_remaining": (end - now).days,
        "price": PRICE_ILS,
    }


@app.post("/api/check")
async def check_subscription(req: CheckRequest):
    """التطبيق يفحص: هل الاشتراك فعّال؟ وكم باقي؟"""
    con = get_db()
    user = con.execute(
        "SELECT * FROM users WHERE device_id = ?",
        (req.device_id.strip(),)).fetchone()

    if user is None:
        con.close()
        return {"ok": True, "active": False, "days_remaining": 0}

    sub = con.execute(
        """SELECT * FROM subscriptions
           WHERE user_id = ? AND is_active = 1
           ORDER BY end_date DESC LIMIT 1""",
        (user["id"],)).fetchone()

    if sub is None:
        con.close()
        return {"ok": True, "active": False, "days_remaining": 0}

    end = datetime.fromisoformat(sub["end_date"])
    now = datetime.now()
    days = (end - now).days

    if days <= 0:
        # انتهى — نحدّث الحالة
        con.execute(
            "UPDATE subscriptions SET is_active=0 WHERE id=?",
            (sub["id"],))
        con.commit()
        con.close()
        return {"ok": True, "active": False, "days_remaining": 0}

    con.close()
    return {
        "ok": True,
        "active": True,
        "days_remaining": days,
        "end_date": sub["end_date"],
    }


@app.get("/api/list-codes")
async def list_codes(admin: str = Depends(verify_admin)):
    """لوحة الإدارة: كل الكودات وحالتها."""
    con = get_db()
    codes = con.execute(
        "SELECT * FROM codes ORDER BY id DESC LIMIT 200").fetchall()
    con.close()
    return {
        "ok": True,
        "codes": [
            {
                "code": c["code"],
                "is_used": bool(c["is_used"]),
                "used_by": c["used_by_device"] or "",
                "activated_at": c["activated_at"] or "",
                "expires_at": c["expires_at"] or "",
            } for c in codes
        ]
    }


@app.post("/api/revoke")
async def revoke_code(req: RevokeRequest,
                      admin: str = Depends(verify_admin)):
    """لوحة الإدارة: إلغاء تفعيل كود.
    الجهاز المرتبط بينوقف فوراً (الاشتراك يصير غير فعّال)،
    والكود يرجع متاحاً لتفعيل جهاز جديد — لتصحيح أي خطأ."""
    code = req.code.strip().upper()
    con = get_db()
    row = con.execute(
        "SELECT * FROM codes WHERE code = ?", (code,)).fetchone()
    if row is None:
        con.close()
        return JSONResponse(
            status_code=404,
            content={"ok": False, "error": "invalid_code"})
    if not row["is_used"]:
        con.close()
        return {"ok": True, "already_free": True}
    # 1) إيقاف كل الاشتراكات المرتبطة بهذا الكود
    con.execute(
        "UPDATE subscriptions SET is_active=0 WHERE code_id=?",
        (row["id"],))
    # 2) تحرير الكود لتفعيل جديد (جهاز بديل / تصحيح خطأ)
    con.execute(
        "UPDATE codes SET is_used=0, used_by_device=NULL, "
        "activated_at=NULL, expires_at=NULL WHERE id=?",
        (row["id"],))
    con.commit()
    con.close()
    gh_backup_db()   # حفظ دائم بعد الإلغاء
    return {"ok": True, "revoked": code}


@app.post("/api/recover-code")
async def make_recovery(req: RecoverRequest,
                        admin: str = Depends(verify_admin)):
    """لوحة الإدارة: توليد رمز استعادة كلمة سر لمستخدم تواصل مع الإدارة.
    الرمز صالح 24 ساعة، لمرة واحدة، ومرتبط باسم المستخدم."""
    username = req.username.strip().lower()
    if not username:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "missing_fields"})
    code = "RC-" + "".join(
        secrets.choice(string.ascii_uppercase + string.digits)
        for _ in range(6))
    now = datetime.now()
    con = get_db()
    con.execute(
        """INSERT INTO recoveries
           (username, code, created_at, expires_at)
           VALUES (?, ?, ?, ?)""",
        (username, code, now.isoformat(),
         (now + timedelta(hours=24)).isoformat()))
    con.commit()
    con.close()
    gh_backup_db()
    return {"ok": True, "username": username, "code": code,
            "expires_at": (now + timedelta(hours=24)).isoformat()}


@app.post("/api/recover-check")
async def check_recovery(req: RecoverCheckRequest):
    """التطبيق يتحقق: هل رمز الاستعادة صحيح لاسم المستخدم هذا؟
    عام (بلا رمز إدارة) — الحماية: الرمز عشوائي + لمرة واحدة + 24 ساعة
    + حد 5 محاولات خاطئة لكل رمز."""
    username = req.username.strip().lower()
    code = req.code.strip().upper()
    if not username or not code:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "missing_fields"})

    con = get_db()
    row = con.execute(
        "SELECT * FROM recoveries WHERE code = ?", (code,)).fetchone()

    if row is None:
        con.close()
        return JSONResponse(
            status_code=404, content={"ok": False, "error": "invalid_code"})

    # نفس الرمز باسم مستخدم مختلف = محاولة تخمين ← نحصيها
    if row["username"].lower() != username:
        con.execute(
            "UPDATE recoveries SET attempts = attempts + 1 WHERE id = ?",
            (row["id"],))
        con.commit()
        con.close()
        return JSONResponse(
            status_code=404, content={"ok": False, "error": "invalid_code"})

    if row["attempts"] >= 5:
        con.close()
        return JSONResponse(
            status_code=429,
            content={"ok": False, "error": "too_many_attempts"})
    if row["used"]:
        con.close()
        return JSONResponse(
            status_code=409, content={"ok": False, "error": "code_used"})
    try:
        exp = datetime.fromisoformat(row["expires_at"])
    except ValueError:
        con.close()
        return JSONResponse(
            status_code=410, content={"ok": False, "error": "code_expired"})
    if datetime.now() > exp:
        con.close()
        return JSONResponse(
            status_code=410, content={"ok": False, "error": "code_expired"})

    # نجاح — استهلاك الرمز (لمرة واحدة)
    con.execute("UPDATE recoveries SET used = 1 WHERE id = ?",
                (row["id"],))
    con.commit()
    con.close()
    gh_backup_db()
    return {"ok": True}


@app.get("/api/stats")
async def stats(admin: str = Depends(verify_admin)):
    """إحصائيات: إيرادات ومشتركين.
    الإيراد = كل كود باع فعلاً (مرة واحدة لكل كود) —
    إلغاء التفعيل ما بنقص الإيراد: اللي بفوت ما بطلع."""
    con = get_db()
    total_codes = con.execute(
        "SELECT COUNT(*) FROM codes").fetchone()[0]
    used_codes = con.execute(
        "SELECT COUNT(*) FROM codes WHERE is_used=1").fetchone()[0]
    sold_codes = con.execute(
        "SELECT COUNT(DISTINCT code_id) FROM subscriptions"
    ).fetchone()[0]
    active_subs = con.execute(
        "SELECT COUNT(*) FROM subscriptions "
        "WHERE is_active=1 AND end_date > ?",
        (datetime.now().isoformat(),)).fetchone()[0]
    con.close()
    return {
        "ok": True,
        "total_codes": total_codes,
        "used_codes": used_codes,
        "available_codes": total_codes - used_codes,
        "active_subscribers": active_subs,
        "revenue": sold_codes * PRICE_ILS,
    }


# ─── لوحة الإدارة (HTML) ───
@app.get("/admin", response_class=HTMLResponse)
async def admin_panel():
    """صفحة ويب بسيطة — تشتغل عالجوال والكمبيوتر."""
    return """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>لوحة إدارة كمّي</title>
<style>
*{font-family:'Segoe UI',Tahoma,sans-serif;margin:0;padding:0;
  box-sizing:border-box}
body{background:#0D1420;color:#EAF0F8;padding:16px}
.card{background:#141D2B;border:1px solid #273447;
      border-radius:12px;padding:18px;margin:12px 0}
h1{color:#F59E0B;font-size:1.6rem;margin-bottom:14px}
h2{color:#8FA3BD;font-size:1rem;margin:10px 0 6px}
.btn{background:#F59E0B;color:#1A1204;border:none;
     border-radius:8px;padding:10px 18px;font-size:15px;
     font-weight:bold;cursor:pointer;width:100%;margin:6px 0}
.btn:hover{background:#FBBF24}
.stat{display:inline-block;background:#1B2636;padding:10px 16px;
      border-radius:8px;margin:4px;text-align:center}
.stat b{display:block;color:#F59E0B;font-size:1.3rem}
.stat span{color:#8FA3BD;font-size:0.75rem}
table{width:100%;border-collapse:collapse;margin:10px 0}
th{background:#1F3A5F;color:#fff;padding:8px;font-size:0.85rem}
td{padding:8px;border-bottom:1px solid #273447;
   font-size:0.85rem;color:#EAF0F8}
.used{color:#34D399}.free{color:#F59E0B}
input{background:#0F1826;border:1px solid #273447;color:#EAF0F8;
      border-radius:8px;padding:10px;width:100%;font-size:14px}
.code-list{background:#0F1826;border:1px solid #273447;
           border-radius:8px;padding:10px;margin:8px 0;
           font-family:monospace;font-size:0.9rem;color:#F59E0B;
           max-height:200px;overflow-y:auto;word-break:break-all}
.mini{background:#7F1D1D;color:#FEE2E2;border:none;border-radius:6px;
      padding:6px 10px;font-size:0.78rem;cursor:pointer;font-weight:bold;
      white-space:nowrap}
.mini:hover{background:#B91C1C}
.mini:disabled{background:#374151;color:#9CA3AF;cursor:wait}
</style>
</head>
<body>
<h1>كمّي | لوحة الإدارة</h1>

<div class="card" id="loginCard">
  <h2>تسجيل الدخول</h2>
  <input type="password" id="tokenInput" placeholder="رمز الإدارة"
         onkeydown="if(event.key==='Enter')login()">
  <button class="btn" onclick="login()">دخول</button>
  <div id="loginMsg" style="margin-top:6px;font-size:0.9rem"></div>
</div>

<div id="mainUI" style="display:none">

<div class="card">
  <h2>الإحصائيات</h2>
  <div id="stats"></div>
</div>

<div class="card">
  <h2>توليد كودات اشتراك</h2>
  <input type="number" id="count" value="10"
         min="1" max="500" placeholder="كم كود؟">
  <button class="btn" onclick="generate(this)">ولّد</button>
  <div class="code-list" id="codes"></div>
</div>

<div class="card">
  <h2>🔑 استعادة كلمة سر لمستخدم</h2>
  <input type="text" id="recuser" placeholder="اسم المستخدم (إنجليزي)">
  <button class="btn" onclick="makeRecovery(this)">ولّد رمز استعادة</button>
  <div class="code-list" id="reccode"></div>
</div>

<div class="card">
  <h2>كل الكودات</h2>
  <button class="btn" onclick="loadCodes(this)">حدّث</button>
  <table id="table"></table>
</div>

</div>

<script>
// شاشة دخول محترفة — الرمز يُحفظ بعد أول نجاح
let TOKEN = localStorage.getItem('kammy_admin_token') || '';
let H = {'X-Admin-Token': TOKEN, 'Content-Type': 'application/json'};
const WAIT = '⏳ جاري الاتصال... إذا استغرق — السيرفر يستيقظ من السكون، أعد المحاولة بعد 30 ثانية';

function showLogin(msg) {
  document.getElementById('loginCard').style.display = '';
  document.getElementById('mainUI').style.display = 'none';
  document.getElementById('loginMsg').innerHTML =
    msg || 'ادخل رمز الإدارة مرة واحدة — يُحفظ بهذا الجهاز.';
  document.getElementById('tokenInput').focus();
}

async function login() {
  TOKEN = document.getElementById('tokenInput').value.trim();
  if (!TOKEN) return;
  H = {'X-Admin-Token': TOKEN, 'Content-Type': 'application/json'};
  const m = document.getElementById('loginMsg');
  m.innerHTML = '<span style="color:#8FA3BD">⏳ جاري التحقق...</span>';
  try {
    const r = await fetch('/api/stats', {headers: H});
    const d = await r.json();
    if (d.ok) {
      localStorage.setItem('kammy_admin_token', TOKEN);
      m.innerHTML = '';
      document.getElementById('loginCard').style.display = 'none';
      document.getElementById('mainUI').style.display = '';
      loadStats();
      loadCodes();
    } else {
      m.innerHTML = '<span style="color:#F87171">❌ الرمز غير صحيح — حاول مرة ثانية</span>';
      document.getElementById('tokenInput').select();
    }
  } catch (e) {
    m.innerHTML = '<span style="color:#F87171">تعذّر الاتصال — <a href="#" onclick="login();return false" style="color:#FBBF24">أعد المحاولة</a> (السيرفر يستيقظ خلال دقيقة)</span>';
  }
}

async function loadStats() {
  const el = document.getElementById('stats');
  el.innerHTML = '<span style="color:#8FA3BD">' + WAIT + '</span>';
  try {
    const r = await fetch('/api/stats', {headers: H});
    const d = await r.json();
    if (!d.ok) {
      localStorage.removeItem('kammy_admin_token');
      showLogin('<span style="color:#F87171">الرمز المحفوظ غير صحيح — أدخل الرمز من جديد:</span>');
      return;
    }
    localStorage.setItem('kammy_admin_token', TOKEN);
    el.innerHTML = `
      <div class="stat"><b>${d.active_subscribers}</b>
        <span>مشترك نشط</span></div>
      <div class="stat"><b>${d.used_codes}</b>
        <span>كود مستعمل</span></div>
      <div class="stat"><b>${d.available_codes}</b>
        <span>كود متاح</span></div>
      <div class="stat"><b>${d.revenue} شيكل</b>
        <span>إيرادات</span></div>`;
  } catch (e) {
    el.innerHTML = '<span style="color:#F87171">تعذّر الاتصال — أعد المحاولة بعد 30 ثانية</span>';
  }
}

async function generate(btn) {
  const box = document.getElementById('codes');
  const n = parseInt(document.getElementById('count').value) || 10;
  btn.disabled = true;
  box.innerHTML = '<span style="color:#8FA3BD">' + WAIT + '</span>';
  try {
    const r = await fetch('/api/generate-codes', {
      method: 'POST',
      headers: H,
      body: JSON.stringify({count: n})
    });
    const d = await r.json();
    if (d.ok && d.codes && d.codes.length) {
      box.innerHTML = d.codes.join('<br>');
      loadStats();
      loadCodes();
    } else {
      box.innerHTML = '<span style="color:#F87171">❌ فشل التوليد: ' +
        (d.error || ('HTTP ' + r.status)) + ' — أعد المحاولة</span>';
    }
  } catch (e) {
    box.innerHTML = '<span style="color:#F87171">تعذّر الاتصال — السيرفر يستيقظ، أعد المحاولة بعد 30 ثانية</span>';
  }
  btn.disabled = false;
}

async function loadCodes(btn) {
  const table = document.getElementById('table');
  if (btn) btn.disabled = true;
  try {
    const r = await fetch('/api/list-codes', {headers: H});
    const d = await r.json();
    if (!d.ok) {
      table.innerHTML = '<tr><td style="color:#F87171">❌ رمز الإدارة غير صحيح</td></tr>';
      return;
    }
    let html = '<tr><th>الكود</th><th>الجهاز</th><th>الحالة</th><th>ينتهي</th><th></th></tr>';
    d.codes.forEach(c => {
      const dev = c.used_by ? (c.used_by.length > 14
        ? c.used_by.slice(0, 12) + '…' : c.used_by) : '—';
      html += `<tr>
        <td>${c.code}</td>
        <td>${dev}</td>
        <td class="${c.is_used ? 'used' : 'free'}">
          ${c.is_used ? 'مستعمل' : 'متاح'}</td>
        <td>${c.expires_at ? c.expires_at.slice(0,10) : '—'}</td>
        <td>${c.is_used
          ? `<button class="mini" onclick="revoke('${c.code}', this)">إلغاء التفعيل</button>`
          : ''}</td>
      </tr>`;
    });
    table.innerHTML = html;
  } catch (e) {
    table.innerHTML = '<tr><td>تعذّر الاتصال — أعد المحاولة بعد 30 ثانية</td></tr>';
  }
  if (btn) btn.disabled = false;
}

async function revoke(code, btn) {
  if (!confirm('إلغاء تفعيل الكود ' + code + '؟\\n\\n' +
      '• الجهاز المرتبط فيه بينوقف فوراً\\n' +
      '• الكود يرجع متاحاً لتفعيل جهاز جديد')) return;
  btn.disabled = true;
  try {
    const r = await fetch('/api/revoke', {
      method: 'POST',
      headers: H,
      body: JSON.stringify({code: code})
    });
    const d = await r.json();
    if (d.ok) {
      loadStats();
      loadCodes();
    } else {
      alert('فشل الإلغاء: ' + (d.error || ('HTTP ' + r.status)));
      btn.disabled = false;
    }
  } catch (e) {
    alert('تعذّر الاتصال — أعد المحاولة بعد 30 ثانية');
    btn.disabled = false;
  }
}

async function makeRecovery(btn) {
  const box = document.getElementById('reccode');
  const uname = document.getElementById('recuser').value.trim();
  if (!uname) {
    box.innerHTML = '<span style="color:#F87171">اكتب اسم المستخدم أولاً</span>';
    return;
  }
  btn.disabled = true;
  box.innerHTML = '<span style="color:#8FA3BD">' + WAIT + '</span>';
  try {
    const r = await fetch('/api/recover-code', {
      method: 'POST',
      headers: H,
      body: JSON.stringify({username: uname})
    });
    const d = await r.json();
    if (d.ok) {
      box.innerHTML =
        'رمز الاستعادة: <b style="font-size:1.15rem;color:#34D399">' +
        d.code + '</b><br><span style="color:#8FA3BD;font-family:sans-serif">' +
        'صالح 24 ساعة × مرة واحدة × لهذا المستخدم فقط.<br>' +
        'أعطه للزبون: يفتح تطبيقه ← «نسيت كلمة السر؟» ← ' +
        'يدخل اسمه + الرمز + كلمة سر جديدة.</span>';
    } else {
      box.innerHTML = '<span style="color:#F87171">❌ فشل التوليد: ' +
        (d.error || ('HTTP ' + r.status)) + '</span>';
    }
  } catch (e) {
    box.innerHTML = '<span style="color:#F87171">تعذّر الاتصال — أعد المحاولة بعد 30 ثانية</span>';
  }
  btn.disabled = false;
}

async function boot() {
  if (!TOKEN) { showLogin(); return; }
  document.getElementById('loginCard').style.display = 'none';
  document.getElementById('mainUI').style.display = '';
  loadStats();   // لو الرمز المحفوظ غلط — بترجع تلقائياً لشاشة الدخول
  loadCodes();
}
boot();
</script>
</body>
</html>"""


# ─── الصحة ───
@app.get("/health")
async def health():
    return {"status": "ok", "service": "KAMMY License Server"}
