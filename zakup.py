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
    "/удали — убрать последнюю (или /удали 4)\n"
    "/грн, /евро — перевести последнюю запись (или /грн 6)\n"
    "/валюта — валюта по умолчанию\n"
    "/таблица — вся таблица закупа\n\n"
    "<b>Пересылка</b>\n"
    "Перешли объявление или кинь фото — запишу одной вещью без цены. "
    "Потом просто пришли число: <code>25</code> — прицеплю цену к ней. "
    "Хочешь поправить старую запись — ответь на её сообщение числом."
)

CODE_RE = re.compile(r"\b([ABab][Ss]?\d{3,4})\b")
PURE_PRICE_RE = re.compile(r"^\s*(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|евро)?\s*$", re.I)
UAH_RE = re.compile(r"(?:₴|\bгрн\b|\bгривен\b|\bгривень\b|\buah\b)", re.I)
EUR_RE = re.compile(r"(?:€|\beur\b|\bевро\b)", re.I)
UA_POST_RE = re.compile(
    r"(нова\s*пошта|укрпошта|продавець|розмір|стан:|старт:|крок:|аукціон|олх|olx)", re.I)
FILLER_RE = re.compile(
    r"\b(за|купил[аи]?|взял[аи]?|отдал[аи]?|заплатил[аи]?|ушло|вышло|всего|итого|цена|"
    r"грн|uah|гривен|евро|eur|руб)\b|[€₴]", re.I)
URL_RE = re.compile(r"https?://\S+")
ANY_PRICE_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|евро)", re.I)
PRICE_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|евро|e\b)?\s*$", re.I)
NOISE_RE = re.compile(r"^(купил[аи]?|взял[аи]?|заказал[аи]?|брал[аи]?)\s+", re.I)


def detect_cur(text):
    """Валюта из текста: UAH / EUR / None, если не сказано."""
    if UAH_RE.search(text or ""):
        return "UAH"
    if EUR_RE.search(text or ""):
        return "EUR"
    return None


def guess_cur(state, text, src=None):
    """Явная валюта → украинские маркеры → валюта этого канала → по умолчанию."""
    explicit = detect_cur(text)
    if explicit:
        if src:
            state.setdefault("src_cur", {})[src] = explicit   # запоминаем канал
        return explicit
    if UA_POST_RE.search(text or ""):
        if src:
            state.setdefault("src_cur", {})[src] = "UAH"
        return "UAH"
    if src:
        known = state.get("src_cur", {}).get(src)
        if known:
            return known
    return None


def uah_per_eur(state):
    """Сколько гривен в евро. Курс monobank, кэш на 6 часов прямо в состоянии."""
    fx = state.setdefault("fx", {})
    if fx.get("rate") and time.time() - fx.get("t", 0) < 6 * 3600:
        return fx["rate"]
    try:
        req = urllib.request.Request("https://api.monobank.ua/bank/currency",
                                     headers={"User-Agent": "zakup-bot"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        row = next(x for x in data
                   if x.get("currencyCodeA") == 978 and x.get("currencyCodeB") == 980)
        rate = float(row.get("rateSell") or row.get("rateCross"))
        fx.update(t=time.time(), rate=rate)
        return rate
    except Exception as e:
        print("курс не получен:", e)
        return fx.get("rate") or float(os.environ.get("UAH_PER_EUR", 48.0))


def to_eur(state, amount, cur):
    if amount is None:
        return None
    if (cur or "EUR").upper() == "UAH":
        return round(amount / uah_per_eur(state), 2)
    return round(amount, 2)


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


def renumber(state):
    """Пересчитать номера подряд с 1 — чтобы в таблице не было дырок."""
    for i, b in enumerate(sorted(state["buys"], key=lambda x: x.get("ts") or ""), 1):
        b["id"] = i
    state["buys"] = sorted(state["buys"], key=lambda b: b["id"])


def next_id(state):
    return max((b.get("id") or 0) for b in state["buys"]) + 1 if state["buys"] else 1


def load():
    if not os.path.exists(STATE):
        return {"offset": 0, "next_id": 1, "buys": []}
    state = json.load(open(STATE, encoding="utf-8"))
    for b in state.get("buys", []):          # досчитываем евро старым записям
        b.setdefault("cur", "EUR")
        if b.get("price") is not None and b.get("eur") is None:
            b["eur"] = to_eur(state, b["price"], b["cur"])
    return state


def money(x, cur="EUR"):
    s = f"{x:.2f}".replace(".", ",")
    return s + (" ₴" if (cur or "EUR").upper() == "UAH" else " €")


def price_str(b):
    """«1200,00 ₴ (≈ 25,40 €)» или просто «25,00 €»."""
    if b["price"] is None:
        return "цена не указана"
    if (b.get("cur") or "EUR").upper() == "UAH":
        eur = b.get("eur")
        tail = f" (≈ {money(eur)})" if eur is not None else ""
        return money(b["price"], "UAH") + tail
    return money(b["price"])


def parse_line(line):
    """Строка → (название, цена, валюта, код)."""
    cur = detect_cur(line)
    # убираем «грн»/«€» до разбора цены, иначе число перестаёт быть последним
    line = UAH_RE.sub(" ", EUR_RE.sub(" ", NOISE_RE.sub("", line.strip())))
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
    name = re.sub(r"\s{2,}", " ", line)
    name = re.sub(r"[\s,;·-]+$", "", name).strip()
    return name, price, cur, code


def add_buy(state, line, photo_id=None, link=None, src=None, name_override=None,
            uid=None):
    name, price, cur, code = parse_line(line)
    if name_override is not None:
        name = name_override
    if not name and price is None and not photo_id:
        return None
    now = datetime.now(TZ)
    buy = {"id": next_id(state), "uid": uid, "ts": now.isoformat(timespec="seconds"),
           "date": now.strftime("%Y-%m-%d"), "name": name, "price": price,
           "cur": cur or state.get("default_cur", "EUR"),
           "code": code, "photo": photo_id, "link": link, "src": src,
           "raw": line.strip()}
    buy["eur"] = to_eur(state, price, buy["cur"])
    state["buys"].append(buy)
    return buy


def eur_of(b):
    if b.get("eur") is not None:
        return b["eur"]
    return 0 if b["price"] is None or (b.get("cur") or "EUR").upper() == "UAH" else b["price"]


def month_total(state, ym):
    return sum(eur_of(b) for b in state["buys"] if b["date"].startswith(ym))


def fmt(b):
    bits = [b["name"] or "(без названия)", price_str(b)]
    if b["code"]:
        bits.append(b["code"])
    if b.get("src"):
        bits.append("из " + b["src"])
    return " — ".join(bits)


def handle_command(state, chat_id, cmd, arg=None):
    now = datetime.now(TZ)
    buys = state["buys"]
    if cmd in ("/start", "/help", "/помощь"):
        say(chat_id, HELP)
    elif cmd in ("/итог", "/total", "/itog"):
        total = sum(eur_of(b) for b in buys)
        this = month_total(state, now.strftime("%Y-%m"))
        uah = [b for b in buys if (b.get("cur") or "EUR").upper() == "UAH"]
        no_price = sum(1 for b in buys if b["price"] is None)
        txt = (f"<b>Закуп</b>\nВсего: {len(buys)} вещей на {money(total)}\n"
               f"В этом месяце: {money(this)}")
        if uah:
            txt += (f"\nИз них в гривне: {len(uah)} шт. по курсу "
                    f"{uah_per_eur(state):.2f} ₴/€")
        if no_price:
            txt += f"\n⚠️ Без цены: {no_price} шт."
        say(chat_id, txt)
    elif cmd in ("/сегодня", "/today"):
        today = now.strftime("%Y-%m-%d")
        rows = [b for b in buys if b["date"] == today]
        if not rows:
            say(chat_id, "Сегодня пусто.")
        else:
            s = sum(eur_of(b) for b in rows)
            say(chat_id, "<b>Сегодня</b>\n" + "\n".join("• " + fmt(b) for b in rows)
                + f"\n\nИтого: {money(s)}")
    elif cmd in ("/последние", "/last"):
        rows = buys[-10:]
        if not rows:
            say(chat_id, "Пока ничего не записано.")
        else:
            say(chat_id, "<b>Последние</b>\n" + "\n".join(f"#{b['id']} " + fmt(b) for b in rows))
    elif cmd in ("/удали", "/отмена", "/undo"):
        if arg and arg.isdigit():
            b = next((x for x in buys if x["id"] == int(arg)), None)
            if not b:
                say(chat_id, f"Записи #{arg} нет.")
                return
            buys.remove(b)
            renumber(state)
            say(chat_id, "Удалил: " + fmt(b) + f"\nОсталось {len(buys)}, номера пересчитаны.")
        elif not buys:
            say(chat_id, "Удалять нечего.")
        else:
            b = buys.pop()
            renumber(state)
            say(chat_id, "Удалил: " + fmt(b) + f"\nОсталось {len(buys)}, номера пересчитаны.")
    elif cmd in ("/таблица", "/csv", "/экспорт", "/все"):
        if not buys:
            say(chat_id, "Пока пусто.")
            return
        rows, total = [], 0.0
        for b in buys:
            total += eur_of(b)
            p = price_str(b) if b["price"] is not None else "— €"
            code = f" [{b['code']}]" if b["code"] else ""
            rows.append(f"#{b['id']} {b['date'][5:]} {p:>10}  {(b['name'] or '?')[:32]}{code}")
        head = f"<b>Закуп — {len(buys)} вещей на {money(total)}</b>\n\n"
        body = "\n".join(rows)
        if len(head) + len(body) > 3800:          # лимит сообщения Telegram
            body = "…показаны последние 40…\n" + "\n".join(rows[-40:])
        say(chat_id, head + "<pre>" + body + "</pre>"
            + f'\n\n<a href="{CSV_URL}">скачать zakup.csv</a>')
    elif cmd in ("/грн", "/uah", "/евро", "/eur"):
        want = "UAH" if cmd in ("/грн", "/uah") else "EUR"
        b = buys[-1] if buys else None
        if arg and arg.isdigit():
            b = next((x for x in buys if x["id"] == int(arg)), None)
        if not b:
            say(chat_id, "Нет такой записи.")
            return
        b["cur"] = want
        b["eur"] = to_eur(state, b["price"], want)
        if b.get("src"):
            state.setdefault("src_cur", {})[b["src"]] = want
        say(chat_id, f"Перевёл в {want}:\n#{b['id']} " + fmt(b)
            + f"\n\nЗа {now.strftime('%m.%Y')}: {money(month_total(state, now.strftime('%Y-%m')))}")
    elif cmd in ("/валюта", "/cur"):
        cur = state.get("default_cur", "EUR")
        state["default_cur"] = "UAH" if cur == "EUR" else "EUR"
        say(chat_id, f"Валюта по умолчанию: <b>{state['default_cur']}</b>. "
                     "Если в сообщении есть «грн» или «€» — она важнее.")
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


def handle(state, upd, uid=None):
    m = upd.get("message") or upd.get("channel_post")
    if not m or m["chat"]["type"] != "private":
        return
    chat_id = m["chat"]["id"]
    photo_id = m["photo"][-1]["file_id"] if m.get("photo") else None
    text = (m.get("text") or m.get("caption") or "").strip()
    now = datetime.now(TZ)

    if text.startswith("/"):
        parts = text.split()
        handle_command(state, chat_id, parts[0].split("@")[0].lower(),
                       parts[1] if len(parts) > 1 else None)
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
        b["cur"] = detect_cur(text) or b.get("cur") or state.get("default_cur", "EUR")
        b["eur"] = to_eur(state, b["price"], b["cur"])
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
                c2 = guess_cur(state, text, b.get("src"))
                if c2:
                    b["cur"] = c2
                am = ANY_PRICE_RE.search(text)
                if am and b["price"] is None:
                    b["price"] = float(am.group(1).replace(",", "."))
                b["eur"] = to_eur(state, b["price"], b["cur"])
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
        cur = guess_cur(state, text, src)
        am = ANY_PRICE_RE.search(text)
        if am:
            price = float(am.group(1).replace(",", "."))
        name = short_name(text) if text else "фото"
        cm = CODE_RE.search(text)
        b = add_buy(state, text or "фото", photo_id=photo_id, link=link,
                    src=src, name_override=name, uid=uid)
        if b is None:
            return
        b["price"] = price
        if cur:
            b["cur"] = cur
        b["eur"] = to_eur(state, price, b["cur"])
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
        b = add_buy(state, line, uid=f"{uid}:{len(added)}" if uid else None)
        if b:
            added.append(b)

    if not added:
        say(chat_id, "Не разобрал. Напиши: вещь и цену, например <code>барбур куртка 25</code>")
        return

    s = sum(eur_of(b) for b in added)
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
        w.writerow(["id", "дата", "вещь", "цена", "валюта", "цена_eur", "код",
                    "откуда", "ссылка", "исходник"])
        for b in state["buys"]:
            w.writerow([b["id"], b["date"], b["name"],
                        ("" if b["price"] is None else f"{b['price']:.2f}"),
                        b.get("cur") or "EUR",
                        ("" if b.get("eur") is None else f"{b['eur']:.2f}"),
                        b["code"] or "", b.get("src") or "", b.get("link") or "",
                        b["raw"]])


IN_CI = bool(os.environ.get("GITHUB_ACTIONS"))
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", 50 * 60))   # < лимита job'а
POLL = 50                                                      # long polling, сек


def key(b):
    return b.get("uid") or f"{b.get('date')}|{b.get('name')}|{b.get('price')}"


def save(state):
    """Слить своё состояние с тем, что лежит в репо, и только потом писать."""
    if IN_CI:
        subprocess.run(["git", "pull", "--rebase", "-q"], capture_output=True)
    disk = None
    if os.path.exists(STATE):
        try:
            disk = json.load(open(STATE, encoding="utf-8"))
        except Exception:
            disk = None
    if disk and disk.get("buys"):
        merged = {key(b): b for b in disk["buys"]}
        for b in state["buys"]:
            k = key(b)
            if k in merged:
                b["id"] = merged[k]["id"]      # номер из репо — он главный
                merged[k] = b                  # но правки (валюта, цена) применяем
            else:
                b["id"] = max((x.get("id") or 0) for x in merged.values()) + 1
                merged[k] = b
        state["buys"] = sorted(merged.values(), key=lambda b: b["id"])
        state["offset"] = max(state.get("offset", 0), disk.get("offset", 0))
        for s, c in (disk.get("src_cur") or {}).items():
            state.setdefault("src_cur", {}).setdefault(s, c)
    state.pop("next_id", None)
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
            handle(state, upd, uid=str(upd.get("update_id")))
        except Exception as e:
            print("FAILED update", upd.get("update_id"), e)
        state["offset"] = upd["update_id"] + 1
    return bool(updates)


def main():
    if IN_CI:
        subprocess.run(["git", "config", "user.name", "zakup-bot"], capture_output=True)
        subprocess.run(["git", "config", "user.email",
                        "bot@users.noreply.github.com"], capture_output=True)
        subprocess.run(["git", "pull", "--rebase", "-q"], capture_output=True)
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
