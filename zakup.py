"""Закупочный бот @styxzakup_bot.

Олег кидает в бота, что купил — одной строкой на вещь. Бот разбирает текст,
записывает в zakup.json, дублирует читаемой таблицей в zakup.csv и отвечает
подтверждением: что записал, каким кодом и сколько всего потрачено за месяц.

Запускается по расписанию из GitHub Actions (zakup.yml): забирает накопившиеся
сообщения через getUpdates, отвечает и сохраняет состояние в zakup.json.
"""
import csv
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

TOKEN = os.environ["ZAKUP_BOT_TOKEN"]
STATE = "zakup.json"
CSV_FILE = "zakup.csv"
CSV_URL = "https://raw.githubusercontent.com/joinfot/lingofy-tg/main/zakup.csv"
TZ = timezone(timedelta(hours=1))  # Europe/Berlin зимой

HELP = (
    "Кидай, что купил — одна вещь = одна строка. Можно пачкой:\n\n"
    "<code>барбур куртка 25\n"
    "лакост пуловер 12\n"
    "b0043 стоун айленд поло 30</code>\n\n"
    "Цена — последнее число в строке, в евро. Код вида A0088 / B0043 / BS0006 "
    "подхватывается сам, если он в строке есть.\n\n"
    "<b>Команды</b>\n"
    "/итог — сколько потрачено всего и за месяц\n"
    "/сегодня — что купил сегодня\n"
    "/последние — последние 10 записей\n"
    "/удали — убрать последнюю запись\n"
    "/таблица — вся таблица закупа\n\n"
    "<b>Пересылка</b>\n"
    "Перешли объявление или кинь фото — запишу одной вещью без цены. "
    "Потом просто пришли число: <code>25</code> — прицеплю цену к ней. "
    "Хочешь поправить старую запись — ответь на её сообщение числом."
)

CODE_RE = re.compile(r"\b([ABab][Ss]?\d{3,4})\b")
PURE_PRICE_RE = re.compile(r"^\s*(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|евро)?\s*$", re.I)
FILLER_RE = re.compile(
    r"\b(за|купил[аи]?|взял[аи]?|отдал[аи]?|заплатил[аи]?|ушло|вышло|всего|итого|цена|"
    r"грн|uah|гривен|евро|eur|руб)\b|[€₴]", re.I)
URL_RE = re.compile(r"https?://\S+")
ANY_PRICE_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|евро)", re.I)
PRICE_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|евро|e\b)?\s*$", re.I)
NOISE_RE = re.compile(r"^(купил[аи]?|взял[аи]?|заказал[аи]?|брал[аи]?)\s+", re.I)


def api(method, payload):
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=POLL + 20) as r:
        res = json.load(r)
    if not res.get("ok"):
        raise RuntimeError(res)
    return res["result"]


def say(chat_id, text):
    api("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                        "disable_web_page_preview": True})


def load():
    if os.path.exists(STATE):
        return json.load(open(STATE, encoding="utf-8"))
    return {"offset": 0, "next_id": 1, "buys": []}


def money(x):
    return f"{x:.2f}".replace(".", ",") + " €"


def parse_line(line):
    """Строка → (название, цена или None, код или None)."""
    line = NOISE_RE.sub("", line.strip())
    code = None
    m = CODE_RE.search(line)
    if m:
        code = m.group(1).upper()
        line = (line[:m.start()] + line[m.end():]).strip()
    price = None
    m = PRICE_RE.search(line)
    if m:
        price = float(m.group(1).replace(",", "."))
        line = line[:m.start()].strip()
    name = re.sub(r"[\s,;·-]+$", "", line).strip()
    return name, price, code


def add_buy(state, line, photo_id=None, link=None, src=None, name_override=None):
    name, price, code = parse_line(line)
    if name_override is not None:
        name = name_override
    if not name and price is None and not photo_id:
        return None
    now = datetime.now(TZ)
    buy = {"id": state["next_id"], "ts": now.isoformat(timespec="seconds"),
           "date": now.strftime("%Y-%m-%d"), "name": name, "price": price,
           "code": code, "photo": photo_id, "link": link, "src": src,
           "raw": line.strip()}
    state["next_id"] += 1
    state["buys"].append(buy)
    return buy


def month_total(state, ym):
    return sum(b["price"] or 0 for b in state["buys"] if b["date"].startswith(ym))


def fmt(b):
    bits = [b["name"] or "(без названия)"]
    if b["price"] is not None:
        bits.append(money(b["price"]))
    else:
        bits.append("цена не указана")
    if b["code"]:
        bits.append(b["code"])
    if b.get("src"):
        bits.append("из " + b["src"])
    return " — ".join(bits)


def handle_command(state, chat_id, cmd):
    now = datetime.now(TZ)
    buys = state["buys"]
    if cmd in ("/start", "/help", "/помощь"):
        say(chat_id, HELP)
    elif cmd in ("/итог", "/total", "/itog"):
        total = sum(b["price"] or 0 for b in buys)
        this = month_total(state, now.strftime("%Y-%m"))
        no_price = sum(1 for b in buys if b["price"] is None)
        txt = (f"<b>Закуп</b>\nВсего: {len(buys)} вещей на {money(total)}\n"
               f"В этом месяце: {money(this)}")
        if no_price:
            txt += f"\n⚠️ Без цены: {no_price} шт."
        say(chat_id, txt)
    elif cmd in ("/сегодня", "/today"):
        today = now.strftime("%Y-%m-%d")
        rows = [b for b in buys if b["date"] == today]
        if not rows:
            say(chat_id, "Сегодня пусто.")
        else:
            s = sum(b["price"] or 0 for b in rows)
            say(chat_id, "<b>Сегодня</b>\n" + "\n".join("• " + fmt(b) for b in rows)
                + f"\n\nИтого: {money(s)}")
    elif cmd in ("/последние", "/last"):
        rows = buys[-10:]
        if not rows:
            say(chat_id, "Пока ничего не записано.")
        else:
            say(chat_id, "<b>Последние</b>\n" + "\n".join(f"#{b['id']} " + fmt(b) for b in rows))
    elif cmd in ("/удали", "/отмена", "/undo"):
        if not buys:
            say(chat_id, "Удалять нечего.")
        else:
            b = buys.pop()
            say(chat_id, "Удалил: " + fmt(b))
    elif cmd in ("/таблица", "/csv", "/экспорт", "/все"):
        if not buys:
            say(chat_id, "Пока пусто.")
            return
        rows, total = [], 0.0
        for b in buys:
            total += b["price"] or 0
            p = money(b["price"]) if b["price"] is not None else "— €"
            code = f" [{b['code']}]" if b["code"] else ""
            rows.append(f"#{b['id']} {b['date'][5:]} {p:>10}  {(b['name'] or '?')[:32]}{code}")
        head = f"<b>Закуп — {len(buys)} вещей на {money(total)}</b>\n\n"
        body = "\n".join(rows)
        if len(head) + len(body) > 3800:          # лимит сообщения Telegram
            body = "…показаны последние 40…\n" + "\n".join(rows[-40:])
        say(chat_id, head + "<pre>" + body + "</pre>"
            + f'\n\n<a href="{CSV_URL}">скачать zakup.csv</a>')
    else:
        say(chat_id, "Не знаю такой команды. /help")


def forward_src(m):
    """Откуда переслано — имя канала/чата/человека, или None если не пересылка."""
    o = m.get("forward_origin") or {}
    if o:
        ch = o.get("chat") or o.get("sender_chat") or {}
        if ch.get("title"):
            return ch["title"]
        u = o.get("sender_user") or {}
        nm = " ".join(x for x in [u.get("first_name"), u.get("last_name")] if x)
        return nm or o.get("sender_user_name") or "пересылки"
    if m.get("forward_from_chat"):
        return m["forward_from_chat"].get("title") or "канала"
    if m.get("forward_from"):
        u = m["forward_from"]
        return " ".join(x for x in [u.get("first_name"), u.get("last_name")] if x) or "пересылки"
    if m.get("forward_sender_name"):
        return m["forward_sender_name"]
    return None


def open_buy(state, target_id=None):
    """Последняя запись без цены (или запись по номеру)."""
    if target_id is not None:
        for b in state["buys"]:
            if b["id"] == target_id:
                return b
        return None
    for b in reversed(state["buys"]):
        if b["price"] is None:
            return b
    return None


def short_name(text, limit=70):
    for line in text.splitlines():
        line = URL_RE.sub("", line).strip(" -–—•·|")
        if len(line) >= 3:
            return line[:limit].strip()
    return (URL_RE.sub("", text).strip()[:limit] or "пересланное")


def handle(state, upd):
    m = upd.get("message") or upd.get("channel_post")
    if not m or m["chat"]["type"] != "private":
        return
    chat_id = m["chat"]["id"]
    photo_id = m["photo"][-1]["file_id"] if m.get("photo") else None
    text = (m.get("text") or m.get("caption") or "").strip()
    now = datetime.now(TZ)

    if text.startswith("/"):
        handle_command(state, chat_id, text.split()[0].split("@")[0].lower())
        return

    # «25» или «25 €» отдельным сообщением → цена к последней вещи без цены.
    pm = None
    if text and not photo_id:
        pm = PURE_PRICE_RE.match(text)
        if not pm:
            stripped = FILLER_RE.sub(" ", text).strip()
            if len(stripped) <= 12:
                pm = PURE_PRICE_RE.match(stripped)
    if pm:
        target_id = None
        rep = m.get("reply_to_message")
        if rep:
            rm = re.search(r"#(\d+)", rep.get("text") or rep.get("caption") or "")
            if rm:
                target_id = int(rm.group(1))
        b = open_buy(state, target_id)
        if not b:
            say(chat_id, "Не к чему прицепить цену — сначала кинь вещь.")
            return
        b["price"] = float(pm.group(1).replace(",", "."))
        say(chat_id, f"💶 Цена записана:\n#{b['id']} " + fmt(b)
            + f"\n\nЗа {now.strftime('%m.%Y')}: {money(month_total(state, now.strftime('%Y-%m')))}")
        return

    src = forward_src(m)
    link = (URL_RE.search(text).group(0) if URL_RE.search(text) else None)

    # Альбом приходит отдельными сообщениями с общим media_group_id —
    # склеиваем в одну вещь, а не плодим «фото» на каждый кадр.
    mg = m.get("media_group_id")
    if mg:
        for b in reversed(state["buys"][-30:]):
            if b.get("mgid") != mg:
                continue
            if photo_id:
                b.setdefault("photos", []).append(photo_id)
                b["photo"] = b.get("photo") or photo_id
            if text and (b["name"] in ("фото", "") or not b["name"]):
                b["name"] = short_name(text)
                b["raw"] = text.strip()
                am = ANY_PRICE_RE.search(text)
                if am and b["price"] is None:
                    b["price"] = float(am.group(1).replace(",", "."))
                cm = CODE_RE.search(text)
                if cm and not b["code"]:
                    b["code"] = cm.group(1).upper()
                say(chat_id, f"📥 Альбом, записал:\n#{b['id']} " + fmt(b)
                    + ("\n\nНапиши, за сколько купил — просто число."
                       if b["price"] is None else ""))
            return

    # Пересылка, фото или ссылка — это ОДНА вещь, а не строки.
    if src or photo_id or (link and len(text.splitlines()) > 1):
        price = None
        am = ANY_PRICE_RE.search(text)
        if am:
            price = float(am.group(1).replace(",", "."))
        name = short_name(text) if text else "фото"
        cm = CODE_RE.search(text)
        b = add_buy(state, text or "фото", photo_id=photo_id, link=link,
                    src=src, name_override=name)
        if b is None:
            return
        b["price"] = price
        if mg:
            b["mgid"] = mg
            b["photos"] = [photo_id] if photo_id else []
        if cm:
            b["code"] = cm.group(1).upper()
        head = "📥 Переслано" if src else ("📷 Фото" if photo_id and not text else "🔗 Ссылка")
        if price is None:
            say(chat_id, f"{head}, записал без цены:\n#{b['id']} " + fmt(b)
                + "\n\nНапиши следующим сообщением, за сколько купил — просто число.")
        else:
            say(chat_id, f"{head}, записал:\n#{b['id']} " + fmt(b)
                + f"\n\nЗа {now.strftime('%m.%Y')}: {money(month_total(state, now.strftime('%Y-%m')))}")
        return

    if not text:
        return

    added = []
    for line in text.splitlines():
        if not line.strip():
            continue
        b = add_buy(state, line)
        if b:
            added.append(b)

    if not added:
        say(chat_id, "Не разобрал. Напиши: вещь и цену, например <code>барбур куртка 25</code>")
        return

    s = sum(b["price"] or 0 for b in added)
    lines = [f"✅ Записал {len(added)}:" if len(added) > 1 else "✅ Записал:"]
    lines += [f"#{b['id']} " + fmt(b) for b in added]
    if len(added) > 1:
        lines.append(f"\nЗа раз: {money(s)}")
    lines.append(f"За {now.strftime('%m.%Y')}: {money(month_total(state, now.strftime('%Y-%m')))}")
    if any(b["price"] is None for b in added):
        lines.append("\nУ части нет цены — пришли её числом следующим сообщением.")
    say(chat_id, "\n".join(lines))


def write_csv(state):
    with open(CSV_FILE, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "дата", "вещь", "цена_eur", "код", "откуда", "ссылка", "исходник"])
        for b in state["buys"]:
            w.writerow([b["id"], b["date"], b["name"],
                        ("" if b["price"] is None else f"{b['price']:.2f}"),
                        b["code"] or "", b.get("src") or "", b.get("link") or "",
                        b["raw"]])


IN_CI = bool(os.environ.get("GITHUB_ACTIONS"))
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", 50 * 60))   # < лимита job'а
POLL = 50                                                      # long polling, сек


def save(state):
    json.dump(state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    write_csv(state)


def git_push():
    """Сохранить таблицы в репо сразу, а не в конце job'а."""
    if not IN_CI:
        return
    try:
        if not subprocess.run(["git", "status", "--porcelain", STATE, CSV_FILE],
                              capture_output=True, text=True).stdout.strip():
            return
        subprocess.run(["git", "config", "user.name", "zakup-bot"], check=True)
        subprocess.run(["git", "config", "user.email",
                        "bot@users.noreply.github.com"], check=True)
        subprocess.run(["git", "add", STATE, CSV_FILE], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "zakup"], check=True)
        for _ in range(3):
            if (subprocess.run(["git", "pull", "--rebase", "-q"]).returncode == 0
                    and subprocess.run(["git", "push", "-q"]).returncode == 0):
                return
            time.sleep(5)
    except Exception as e:
        print("git push failed:", e)


def poll_once(state):
    """Один длинный опрос. True — если что-то изменилось."""
    try:
        updates = api("getUpdates", {"offset": state["offset"], "timeout": POLL,
                                     "allowed_updates": ["message"]})
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print("getUpdates:", e)
        time.sleep(5)
        return False
    for upd in updates:
        try:
            handle(state, upd)
        except Exception as e:
            print("FAILED update", upd.get("update_id"), e)
        state["offset"] = upd["update_id"] + 1
    return bool(updates)


def main():
    state = load()
    if os.environ.get("ZAKUP_ONCE"):
        poll_once(state)
        save(state)
        return
    started = time.time()
    seen = 0
    while time.time() - started < LOOP_SECONDS:
        if poll_once(state):
            seen += 1
            save(state)
            git_push()
    save(state)
    total = sum(b["price"] or 0 for b in state["buys"])
    print(f"смена окончена: пачек {seen}, записей {len(state['buys'])}, на {total:.2f}")


main()
