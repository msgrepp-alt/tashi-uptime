#!/usr/bin/env python3
"""Проверка, что TASHI работает: ходит на сайт снаружи, как обычный пользователь.

Запуск каждые 5 минут (systemd-таймер на 31.128.47.200 и GitHub Actions как страховка).
Проверяет: /healthz, страницу приложения и её файлы интерфейса (иначе белый экран),
лендинг tashi.chat, срок сертификата. Два провала подряд -> сообщение Лене в Telegram,
восстановление -> одно сообщение «снова работает». Повтор тревоги раз в 2 часа, пока лежит.

MODE=external — только «сервер не отвечает вовсе» (для GitHub).
Переменные: TG_TOKEN, TG_CHAT (обязательные), STATE_FILE (по умолчанию ./tashi-watch.json),
WATCH_NAME (кто проверяет: «сервер» / «GitHub»).
Код выхода: 0 — всё работает, 1 — есть проблема (для логов и GitHub).
"""
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

APP = "https://app.tashi.chat"
LANDING = "https://tashi.chat/"
UA = "tashi-watch/1.0"
FAILS_TO_ALERT = 2
REPEAT_SEC = 2 * 3600
CERT_WARN_DAYS = 10


def get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def check_all():
    problems = []

    def step(name, fn):
        try:
            fn()
        except Exception as e:  # любая ошибка проверки = проблема, текст в сообщение
            problems.append(f"{name}: {type(e).__name__}: {str(e)[:150]}")

    def healthz():
        code, body = get(APP + "/healthz")
        if code != 200 or b'"ok":true' not in body.replace(b" ", b""):
            raise RuntimeError(f"ответ {code} {body[:80]!r}")

    def app_page():
        code, body = get(APP + "/")
        html = body.decode("utf-8", "replace")
        assets = sorted(set(re.findall(r'(?:src|href)="(/assets/[^"]+\.(?:js|css))"', html)))
        if code != 200 or not any(a.endswith(".js") for a in assets):
            raise RuntimeError(f"страница {code}, скриптов интерфейса нет")
        for a in assets:
            c, b = get(APP + a)
            if c != 200 or len(b) < (200 if a.endswith(".js") else 1):
                raise RuntimeError(f"файл {a}: {c}, {len(b)} байт")

    def landing():
        code, body = get(LANDING)
        if code != 200 or len(body) < 1000:
            raise RuntimeError(f"ответ {code}, {len(body)} байт")

    step("сервер TASHI (healthz)", healthz)
    step("приложение app.tashi.chat", app_page)
    step("сайт tashi.chat", landing)

    warn = None
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection(("app.tashi.chat", 443), timeout=15) as s:
            with ctx.wrap_socket(s, server_hostname="app.tashi.chat") as t:
                exp = ssl.cert_time_to_seconds(t.getpeercert()["notAfter"])
        days = int((exp - time.time()) // 86400)
        if days < CERT_WARN_DAYS:
            warn = f"сертификат app.tashi.chat истекает через {days} дн."
    except Exception:
        pass  # отказ TLS уже поймали проверки выше; здесь только срок сертификата
    return problems, warn


def send(text):
    token, chat = os.environ["TG_TOKEN"], os.environ["TG_CHAT"]
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "disable_web_page_preview": "true"}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=20).read()


def main():
    state_file = os.environ.get("STATE_FILE", "tashi-watch.json")
    who = os.environ.get("WATCH_NAME", "проверка")
    try:
        with open(state_file) as f:
            st = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        st = {}  # первый запуск или битый файл — начинаем с чистого состояния

    if os.environ.get("MODE") == "external":
        # Внешняя страховка (GitHub): поломки сайта ловит проверка на сервере, здесь —
        # только «сервер не отвечает вовсе», чтобы не дублировать тревоги.
        problems, warn = [], None
        try:
            socket.create_connection(("app.tashi.chat", 443), timeout=20).close()
        except OSError as e:
            problems.append(f"сервер 31.128.47.200 не отвечает: {e}")
    else:
        problems, warn = check_all()
    now = time.time()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    if problems:
        st["fails"] = st.get("fails", 0) + 1
        st.setdefault("down_since", stamp)
        due = now - st.get("alerted_at", 0) > REPEAT_SEC
        if st["fails"] >= FAILS_TO_ALERT and (not st.get("down") or due):
            send("TASHI не работает (" + who + ", с " + st["down_since"] + ").\n" + "\n".join(problems))
            st["down"], st["alerted_at"] = True, now
    else:
        if st.get("down"):
            send(f"TASHI снова работает ({who}). Не работал с {st.get('down_since')}.")
        st = {"last_ok": stamp, "warned_day": st.get("warned_day")}
    if warn and st.get("warned_day") != stamp[:10]:
        send("TASHI: " + warn)
        st["warned_day"] = stamp[:10]

    tmp = state_file + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, state_file)
    print(stamp, "OK" if not problems else "FAIL: " + " | ".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
