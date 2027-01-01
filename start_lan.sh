#!/usr/bin/env bash
cd "$(dirname "$0")"
if command -v node >/dev/null 2>&1; then
  node server.js 8080
elif command -v python3 >/dev/null 2>&1; then
  python3 server.py 8080
else
  echo "กรุณาติดตั้ง Node.js หรือ Python 3 หรือเปิดไฟล์ index.html เพื่อเล่นคนเดียว"
fi
