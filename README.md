# Netflix Cookie Checker

FE (Next.js) + BE (Flask) + optional CLI.  
**Chỉ dùng cookie tài khoản bạn sở hữu / được phép kiểm tra.**

## Cấu trúc

```text
backend/            ← API Flask + job nền + Supabase
  app.py
  checker/
  .env.example
  requirements.txt
  start_backend.bat

frontend-next/      ← Next.js 15 (user + admin)
  src/app/          ← /  ·  /admin
  src/components/
  src/lib/
  .env.example
  start_frontend.bat

checker/            ← CLI checker (main.py)
cookies/            ← bỏ file cookie vào đây (CLI)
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
# NEXT_PUBLIC_API_BASE=http://127.0.0.1:5050
npm install
npm run dev
```

→ User: `http://127.0.0.1:3000/`  
→ Admin: `http://127.0.0.1:3000/admin`

Hoặc: `backend\start_backend.bat` + `frontend-next\start_frontend.bat`.

### 3) CLI (tuỳ chọn)

```bash
# venv + pip install -r requirements.txt
# bỏ cookie vào cookies/
python main.py
```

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
NEXT_PUBLIC_API_BASE=http://127.0.0.1:5050
```

## Lưu ý bảo mật

- Không commit `.env` / cookie thật
- Repo chỉ chứa `.env.example`
- Tắt FE **không** dừng job check trên BE
