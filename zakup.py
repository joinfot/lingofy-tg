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
    "/таблица — ссылка на таблицу"
)

CODE_RE = re.compile(r"\b([ABab][Ss]?\d{3,4})\b")
PRICE_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|евро|e\b)?\s*$", re.I)
NOISE_RE = re.compile(r"^(купил[аи]?|взял[аи]?|заказал[аи]?|брал[аи]?)\s+", re.I)


def api(method, payload):
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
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


def add_buy(state, line, photo_id=None):
    name, price, code = parse_line(line)
    if not name and price is None:
        return None
    now = datetime.now(TZ)
    buy = {"id": state["next_id"], "ts": now.isoformat(timespec="seconds"),
           "date": now.strftime("%Y-%m-%d"), "name": name, "price": price,
           "code": code, "photo": photo_id, "raw": line.strip()}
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
    elif cmd in ("/таблица", "/csv", "/экспорт"):
        say(chat_id, f'Таблица закупа: <a href="{CSV_URL}">zakup.csv</a>')
    else:
        say(chat_id, "Не знаю такой команды. /help")


def handle(state, upd):
    m = upd.get("message") or upd.get("channel_post")
    if not m or m["chat"]["type"] != "private":
        return
    chat_id = m["chat"]["id"]
    photo_id = m["photo"][-1]["file_id"] if m.get("photo") else None
    text = (m.get("text") or m.get("caption") or "").strip()

    if text.startswith("/"):
        handle_command(state, chat_id, text.split()[0].split("@")[0].lower())
        return

    if not text:
        if photo_id:
            say(chat_id, "Фото без подписи — не знаю, что это. Подпиши: вещь и цену.")
        return

    added = []
    for line in text.splitlines():
        if not line.strip():
            continue
        b = add_buy(state, line, photo_id)
        if b:
            added.append(b)

    if not added:
        say(chat_id, "Не разобрал. Напиши: вещь и цену, например <code>барбур куртка 25</code>")
        return

    now = datetime.now(TZ)
    s = sum(b["price"] or 0 for b in added)
    lines = [f"✅ Записал {len(added)}:" if len(added) > 1 else "✅ Записал:"]
    lines += [f"#{b['id']} " + fmt(b) for b in added]
    if len(added) > 1:
        lines.append(f"\nЗа раз: {money(s)}")
    lines.append(f"За {now.strftime('%m.%Y')}: {money(month_total(state, now.strftime('%Y-%m')))}")
    if any(b["price"] is None for b in added):
        lines.append("\n⚠️ У части нет цены — допиши /удали и кинь заново с ценой.")
    say(chat_id, "\n".join(lines))


def write_csv(state):
    with open(CSV_FILE, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "дата", "вещь", "цена_eur", "код", "исходник"])
        for b in state["buys"]:
            w.writerow([b["id"], b["date"], b["name"],
                        ("" if b["price"] is None else f"{b['price']:.2f}"),
                        b["code"] or "", b["raw"]])


def main():
    state = load()
    updates = api("getUpdates", {"offset": state["offset"], "timeout": 0,
                                 "allowed_updates": ["message"]})
    for upd in updates:
        try:
            handle(state, upd)
        except Exception as e:
            print("FAILED update", upd.get("update_id"), e)
        state["offset"] = upd["update_id"] + 1
    total = sum(b["price"] or 0 for b in state["buys"])
    print(f"обработано {len(updates)}, записей {len(state['buys'])}, на сумму {total:.2f}")
    json.dump(state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    write_csv(state)


main()
