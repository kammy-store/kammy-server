# -*- coding: utf-8 -*-
"""
KAMMY License Server | سيرفر التراخيص والاشتراكات
FastAPI + SQLite — خفيف وسريع ويعمل على Render.com مجاناً.
نظام كروت الاشتراك: فلة تولّد كودات ← المستخدم يدخل الكود ← يتفعّل 30 يوم.
"""

import os
import secrets
import string
from datetime import datetime, timedelta

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
import sqlite3

# ─── الإعدادات ───
DB_PATH = os.environ.get("KAMMY_DB", "kammy_licenses.db")
ADMIN_TOKEN = os.environ.get("KAMMY_ADMIN_TOKEN", "folla-admin-2024")
SUB_DAYS = 30          # مدة الاشتراك بالأيام
PRICE_ILS = 50         # السعر بالشيكل

app = FastAPI(title="KAMMY License Server", version="1.0.0")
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
    """)
    con.commit()
    con.close()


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


@app.get("/api/stats")
async def stats(admin: str = Depends(verify_admin)):
    """إحصائيات: إيرادات ومشتركين."""
    con = get_db()
    total_codes = con.execute(
        "SELECT COUNT(*) FROM codes").fetchone()[0]
    used_codes = con.execute(
        "SELECT COUNT(*) FROM codes WHERE is_used=1").fetchone()[0]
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
        "revenue": used_codes * PRICE_ILS,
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
</style>
</head>
<body>
<h1>كمّي | لوحة الإدارة</h1>

<div class="card">
  <h2>الإحصائيات</h2>
  <div id="stats"></div>
</div>

<div class="card">
  <h2>توليد كودات اشتراك</h2>
  <input type="number" id="count" value="10"
         min="1" max="500" placeholder="كم كود؟">
  <button class="btn" onclick="generate()">ولّد</button>
  <div class="code-list" id="codes"></div>
</div>

<div class="card">
  <h2>كل الكودات</h2>
  <button class="btn" onclick="loadCodes()">حدّث</button>
  <table id="table"></table>
</div>

<script>
const TOKEN = prompt('أدخل رمز الإدارة:', '');
const H = {'X-Admin-Token': TOKEN, 'Content-Type': 'application/json'};

async function loadStats() {
  const r = await fetch('/api/stats', {headers: H});
  const d = await r.json();
  if (!d.ok) return alert('رمز خاطئ');
  document.getElementById('stats').innerHTML = `
    <div class="stat"><b>${d.active_subscribers}</b>
      <span>مشترك نشط</span></div>
    <div class="stat"><b>${d.used_codes}</b>
      <span>كود مستعمل</span></div>
    <div class="stat"><b>${d.available_codes}</b>
      <span>كود متاح</span></div>
    <div class="stat"><b>${d.revenue} شيكل</b>
      <span>إيرادات</span></div>`;
}

async function generate() {
  const n = parseInt(document.getElementById('count').value) || 10;
  const r = await fetch('/api/generate-codes', {
    method: 'POST',
    headers: H,
    body: JSON.stringify({count: n})
  });
  const d = await r.json();
  if (d.ok) {
    document.getElementById('codes').innerHTML =
      d.codes.join('<br>');
    loadStats();
  }
}

async function loadCodes() {
  const r = await fetch('/api/list-codes', {headers: H});
  const d = await r.json();
  if (!d.ok) return;
  let html = '<tr><th>الكود</th><th>الحالة</th><th>ينتهي</th></tr>';
  d.codes.forEach(c => {
    const used = c.is_used;
    html += `<tr>
      <td>${c.code}</td>
      <td class="${used ? 'used' : 'free'}">
        ${used ? 'مستعمل' : 'متاح'}</td>
      <td>${c.expires_at ? c.expires_at.slice(0,10) : '—'}</td>
    </tr>`;
  });
  document.getElementById('table').innerHTML = html;
}

loadStats();
loadCodes();
</script>
</body>
</html>"""


# ─── الصحة ───
@app.get("/health")
async def health():
    return {"status": "ok", "service": "KAMMY License Server"}
