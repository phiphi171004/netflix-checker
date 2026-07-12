# Netflix Cookie Checker

FE (Next.js) + BE (Flask) + Supabase.  
**Chỉ dùng cookie tài khoản bạn sở hữu / được phép kiểm tra.**

Cookie live lưu trong **database** (Supabase).

## Cấu trúc

```text
backend/            ← API Flask + job nền + Supabase
  app.py
  checker/          ← logic check / batch / DB (dùng bởi BE)
  .env.example
  requirements.txt
  start_backend.bat

frontend-next/      ← Next.js 15
  src/app/          ← / (user)  ·  /admin
  src/components/
  src/lib/
  .env.example
  start_frontend.bat
```

## Chạy local

### 1) Backend

```bash
cd backend
copy .env.example .env
# sửa DATABASE_URL, ADMIN_PASSWORD trong .env
python -m venv ..\venv
..\venv\Scripts\pip.exe install -r requirements.txt
..\venv\Scripts\python.exe app.py
```

→ `http://127.0.0.1:5050`

### 2) Frontend (Next.js)

```bash
cd frontend-next
copy .env.example .env.local
# NEXT_PUBLIC_API_BASE=https://netflix-checker-api.onrender.com
npm install
npm run dev
```

→ User: `http://127.0.0.1:3000/`  
→ Admin: `http://127.0.0.1:3000/admin`  
→ BE (production): `https://netflix-checker-api.onrender.com`

Hoặc: `frontend-next\start_frontend.bat` (trỏ API Render).

## Flow

| Ai | Làm gì |
|----|--------|
| **Admin** | Upload list cookie → BE tạo phiếu → check nền → **LIVE** vào DB |
| **User** | Xem catalog LIVE · tạo login link · xem cookie từ DB |
| **HOLD / FREE / DEAD** | Không lưu catalog user |

Tắt FE **không** dừng job check trên BE.

## Env

### `backend/.env`

```env
DATABASE_URL=postgresql://...
ADMIN_PASSWORD=...
ADMIN_SECRET=...
CHECK_WORKERS=6
CHECK_TIMEOUT=10
CORS_ORIGINS=*
CHECKER_HOST=127.0.0.1
CHECKER_PORT=5050
```

### `frontend-next/.env.local`

```env
NEXT_PUBLIC_API_BASE=https://netflix-checker-api.onrender.com
```

## Deploy backend lên Render

### 1) Dashboard

1. [render.com](https://render.com) → **New** → **Web Service**
2. Connect repo `phiphi171004/netflix-checker`
3. Điền form:

| Field | Giá trị |
|-------|---------|
| **Name** | `netflix-checker-api` (tuỳ tên) |
| **Region** | gần Supabase (vd Singapore) |
| **Root Directory** | `backend` |
| **Runtime** | Python 3 |
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 8 --timeout 300` |
| **Instance type** | Free (hoặc Starter) |

> **Bắt buộc `--workers 1`**: token admin + job check chạy trong process (thread). Nhiều worker sẽ mất session / job.

### 2) Environment Variables (Render → Environment)

| Key | Value |
|-----|--------|
| `DATABASE_URL` | Connection string Supabase (pooler `:6543`, URL-encode password nếu có ký tự đặc biệt) |
| `ADMIN_PASSWORD` | password đăng nhập admin |
| `ADMIN_SECRET` | chuỗi ngẫu nhiên dài (session/token) |
| `CHECK_WORKERS` | `4` (free tier đừng set quá cao) |
| `CHECK_TIMEOUT` | `10` |
| `CORS_ORIGINS` | URL FE, vd `https://xxx.vercel.app` hoặc `*` tạm thời |

Render tự set `PORT` — **không** cần `CHECKER_PORT`.

### 3) Sau khi deploy

- API: `https://netflix-checker-api.onrender.com` (URL Render cấp)
- Health: mở `https://…/api/live-accounts` (JSON ok / list)
- FE: set  
  `NEXT_PUBLIC_API_BASE=https://netflix-checker-api.onrender.com`

### 4) Lưu ý free tier

- Service **sleep** sau ~15 phút không request → request đầu chậm / timeout
- Job check dài có thể bị cắt khi sleep — dùng Starter nếu check lô lớn
- Supabase: dùng **Transaction pooler** (`:6543`) + `sslmode=require` nếu connection string chưa có

### Blueprint (tuỳ chọn)

File `render.yaml` ở root repo — Render → **New Blueprint Instance** → chọn repo.

## Bảo mật

- Không commit `.env` / cookie thật
- Chỉ commit `.env.example`
