import asyncio
import random
import datetime
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from database import (
    SessionLocal,
    Spin,
    Lead,
    PrizeStock,
    ensure_prize_stock,
    get_unused_referral_spins_count,
    use_referral_bonus_spin,
    get_spin_blocks_reset_time,
)
from config import (
    ADMINS,
    CHANNEL_USERNAME,
    CHANNEL_URL,
    SPIN_COOLDOWN_DAYS,
    PRANK_USER_IDS,
    PRANK_TEXT,
    PRANK_SECTOR_INDEX,
    PRIZE_UNLOCK_SPINS,
    CAMPAIGN_START_AT_UTC,
    CAMPAIGN_END_AT_UTC,
)
from bot import get_bot_and_dispatcher

router = APIRouter()

# Захист від подвійного натискання одного користувача
SPIN_LOCKS: dict[str, asyncio.Lock] = {}

# Глобальний захист роздачі подарунків.
# Потрібен, щоб два різні користувачі одночасно не забрали один і той самий слот подарунка.
PRIZE_DISTRIBUTION_LOCK = asyncio.Lock()


def get_spin_lock(user_id_str: str) -> asyncio.Lock:
    if user_id_str not in SPIN_LOCKS:
        SPIN_LOCKS[user_id_str] = asyncio.Lock()
    return SPIN_LOCKS[user_id_str]


def format_time_left(delta: datetime.timedelta) -> str:
    total_seconds = int(delta.total_seconds())

    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60

    if days > 0:
        return f"{days} дн. {hours} год."
    if hours > 0:
        return f"{hours} год. {minutes} хв."
    return f"{minutes} хв."


def is_real_win(prize: str, sector_index: int, is_prank: bool) -> bool:
    if is_prank:
        return False

    if sector_index == 3:
        return False

    if prize == "Нічого":
        return False

    return True


def get_nothing_result() -> tuple[str, int]:
    return "Нічого", 3


def get_excluded_user_ids() -> list[str]:
    """
    Ці користувачі не рахуються як реальні учасники:
    - адміни;
    - prank users.
    """

    excluded_ids = set()

    for admin_id in ADMINS:
        excluded_ids.add(str(admin_id))

    for prank_id in PRANK_USER_IDS:
        excluded_ids.add(str(prank_id))

    return list(excluded_ids)


def get_campaign_start_datetime() -> datetime.datetime | None:
    """
    Якщо CAMPAIGN_START_AT_UTC заданий у config.py,
    рахуємо тільки прокрутки після цієї дати.
    """

    if not CAMPAIGN_START_AT_UTC:
        return None

    try:
        return datetime.datetime.fromisoformat(CAMPAIGN_START_AT_UTC)
    except Exception as e:
        logging.error(f"Invalid CAMPAIGN_START_AT_UTC: {e}")
        return None



def get_campaign_end_datetime() -> datetime.datetime | None:
    """
    Повертає час завершення кампанії з config.py.
    """
    if not CAMPAIGN_END_AT_UTC:
        return None

    try:
        return datetime.datetime.fromisoformat(CAMPAIGN_END_AT_UTC)
    except Exception as e:
        logging.error(f"Invalid CAMPAIGN_END_AT_UTC: {e}")
        return None


def apply_campaign_filter(query):
    campaign_start = get_campaign_start_datetime()

    if campaign_start is None:
        return query

    return query.filter(Spin.datetime >= campaign_start)


def get_real_spin_count(db) -> int:
    """
    Рахує реальні прокрутки:
    - без адмінів;
    - без prank users;
    - за потреби тільки після CAMPAIGN_START_AT_UTC.
    """

    query = db.query(Spin)

    excluded_ids = get_excluded_user_ids()
    if excluded_ids:
        query = query.filter(~Spin.user_id.in_(excluded_ids))

    query = apply_campaign_filter(query)

    return query.count()


def get_awarded_real_prize_count(db) -> int:
    """
    Рахує, скільки реальних подарунків вже роздали.
    "Нічого", prank і адмінські тести не рахуються.
    """

    query = (
        db.query(Spin)
        .filter(Spin.prize != "Нічого")
        .filter(Spin.prize != PRANK_TEXT)
    )

    excluded_ids = get_excluded_user_ids()
    if excluded_ids:
        query = query.filter(~Spin.user_id.in_(excluded_ids))

    query = apply_campaign_filter(query)

    return query.count()


def get_unlocked_prize_slots(real_spin_number: int) -> int:
    """
    Скільки подарункових слотів вже відкрито
    на поточному номері реальної прокрутки.
    """

    return sum(
        1
        for unlock_spin in PRIZE_UNLOCK_SPINS
        if real_spin_number >= unlock_spin
    )


def get_available_gift_prizes(db) -> list[PrizeStock]:
    """
    Доступні саме подарунки.
    Сектор "Нічого" сюди не входить.
    """

    return (
        db.query(PrizeStock)
        .filter(PrizeStock.sector_index != 3)
        .filter(PrizeStock.prize != "Нічого")
        .filter(PrizeStock.weight > 0)
        .filter(PrizeStock.stock > 0)
        .all()
    )


def choose_controlled_prize(
    db,
    real_spin_number: int,
) -> tuple[str, int, PrizeStock | None]:
    """
    Контрольована логіка:

    1. Якщо ще не настав поріг подарунка — падає "Нічого".
    2. Якщо подарунковий слот відкрився — видаємо подарунок.
    3. Якщо всі подарунки закінчились — падає "Нічого".
    """

    unlocked_slots = get_unlocked_prize_slots(real_spin_number)
    awarded_prizes = get_awarded_real_prize_count(db)

    # Подарунок видається лише на точній виграшній позиції.
    # Після неї наступні прокрутки вже не отримують цей подарунок.
    if real_spin_number not in PRIZE_UNLOCK_SPINS:
        prize, sector_index = get_nothing_result()
        return prize, sector_index, None

    if awarded_prizes >= len(PRIZE_UNLOCK_SPINS):
        prize, sector_index = get_nothing_result()
        return prize, sector_index, None

    available_gifts = get_available_gift_prizes(db)

    # Усі подарунки закінчились
    if not available_gifts:
        prize, sector_index = get_nothing_result()
        return prize, sector_index, None

    selected = random.choices(
        available_gifts,
        weights=[p.weight for p in available_gifts],
        k=1,
    )[0]

    return selected.prize, selected.sector_index, selected


async def check_channel_subscription(user_id_str: str, is_admin: bool):
    if is_admin:
        return True
    if not user_id_str.isdigit():
        return False
    bot, _ = get_bot_and_dispatcher()
    for attempt in range(2):
        try:
            member = await asyncio.wait_for(bot.get_chat_member(chat_id=CHANNEL_USERNAME, user_id=int(user_id_str)), timeout=5)
            if member.status in {"creator", "administrator", "member"}:
                return True
            if member.status == "restricted":
                return bool(getattr(member, "is_member", False))
            return False
        except Exception:
            logging.exception("Subscription check failed for %s attempt %s", user_id_str, attempt+1)
            if attempt == 0:
                await asyncio.sleep(0.35)
    return None


async def notify_admins(
    lead: Lead,
    prize: str,
    sector_index: int,
    user_id_str: str,
    is_admin: bool,
    is_prank: bool,
    real_spin_number: int | None = None,
    unlocked_slots: int | None = None,
    awarded_prizes: int | None = None,
    used_bonus_spin: bool = False,
):
    bot, _ = get_bot_and_dispatcher()

    win = is_real_win(
        prize=prize,
        sector_index=sector_index,
        is_prank=is_prank,
    )

    if win:
        title = "🚨🚨🚨 ПЕРЕМОЖЕЦЬ! ВИГРАВ ПОДАРУНОК 🚨🚨🚨"
        result_block = "\n".join(
            [
                "━━━━━━━━━━━━━━━━━━━━",
                f"🎁 ПРИЗ: {prize}",
                "━━━━━━━━━━━━━━━━━━━━",
            ]
        )
    elif is_prank:
        title = "🤣 PRANK USER"
        result_block = f"🎭 Результат: {prize}"
    else:
        title = "🌀 Нова прокрутка"
        result_block = f"Результат: {prize}"

    notes = []
    if is_admin:
        notes.append("🧪 ТЕСТ АДМІНА")
    if is_prank:
        notes.append("🤣 PRANK USER")
    if used_bonus_spin:
        notes.append("🎁 БОНУСНИЙ СПІН")

    admin_note = f" {' | '.join(notes)}" if notes else ""

    telegram_line = (
        f"Telegram: @{lead.username}"
        if lead.username and not lead.username.isdigit()
        else f"User ID: {lead.user_id}"
    )

    caption_parts = [
        f"{title}{admin_note}",
        "",
        f"Заявка №{lead.id}",
        "",
        f"Імʼя: {lead.name}",
        f"Телефон: {lead.phone}",
        telegram_line,
        f"Telegram ID: {user_id_str}",
        "",
        result_block,
    ]

    if real_spin_number is not None:
        caption_parts.extend(
            [
                "",
                "📊 Статистика розіграшу:",
                f"Реальна прокрутка №: {real_spin_number}",
                f"Відкрито подарункових слотів: {unlocked_slots}",
                f"Роздано подарунків: {awarded_prizes}",
            ]
        )

    caption_parts.extend(
        [
            "",
            "🎁 Тип прокрутки: бонусний спін"
            if used_bonus_spin
            else "🎡 Тип прокрутки: звичайна спроба",
            "",
            "⏳ Наступна прокрутка: без обмежень для адміна"
            if is_admin
            else f"⏳ Наступна прокрутка через: {SPIN_COOLDOWN_DAYS} днів або за бонусний спін",
            "",
            f"Внутрішній ID: {user_id_str}_{lead.id}",
        ]
    )

    caption = "\n".join(caption_parts)

    for admin_id in ADMINS:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=caption,
            )
        except Exception as e:
            logging.error(f"Failed to notify admin {admin_id}: {e}")


async def notify_user_win(
    user_id_str: str,
    prize: str,
    sector_index: int,
    is_prank: bool,
):
    if not is_real_win(
        prize=prize,
        sector_index=sector_index,
        is_prank=is_prank,
    ):
        return

    try:
        bot, _ = get_bot_and_dispatcher()

        await bot.send_message(
            chat_id=int(user_id_str),
            text=(
                "🎉 Вітаємо!\n\n"
                f"Твій виграш: {prize}\n\n"
                "Наш адміністратор перевірить заявку та звʼяжеться з тобою."
            ),
        )

    except Exception as e:
        logging.error(f"Failed to send win message to user {user_id_str}: {e}")


# Legacy implementation retained during migration.

async def legacy_spin(request: Request):
    data = await request.json()

    username = data.get("username") or "unknown"
    user_id = data.get("user_id")

    user_id_str = str(user_id) if user_id is not None else "unknown"

    lock = get_spin_lock(user_id_str)

    async with lock:
        db = SessionLocal()

        try:
            ensure_prize_stock(db)

            is_admin = (
                int(user_id_str) in ADMINS
                if user_id_str.isdigit()
                else False
            )

            is_prank_user = (
                int(user_id_str) in PRANK_USER_IDS
                if user_id_str.isdigit()
                else False
            )

            now = datetime.datetime.utcnow()

            campaign_start = get_campaign_start_datetime()
            campaign_end = get_campaign_end_datetime()

            if campaign_start is not None and now < campaign_start:
                return JSONResponse(
                    {
                        "prize": "Нічого",
                        "sector_index": 3,
                        "repeat": True,
                        "message": "Розіграш ще не розпочався. Старт о 08:00 за Києвом.",
                    }
                )

            if campaign_end is not None and now >= campaign_end:
                return JSONResponse(
                    {
                        "prize": "Нічого",
                        "sector_index": 3,
                        "repeat": True,
                        "message": "Розіграш завершено. Дякуємо за участь!",
                    }
                )

            lead = (
                db.query(Lead)
                .filter(Lead.user_id == user_id_str)
                .first()
            )

            if not lead:
                return JSONResponse(
                    {
                        "prize": "Нічого",
                        "sector_index": 3,
                        "repeat": True,
                        "message": "Спочатку пройди реєстрацію в боті.",
                    }
                )

            is_subscribed = await check_channel_subscription(
                user_id_str=user_id_str,
                is_admin=is_admin,
            )

            if not is_subscribed:
                return JSONResponse(
                    {
                        "prize": "Нічого",
                        "sector_index": 3,
                        "repeat": True,
                        "message": (
                            "Щоб крутити колесо, потрібно бути підписаним "
                            f"на наш канал: {CHANNEL_URL}"
                        ),
                    }
                )

            last_spin_query = (
                db.query(Spin)
                .filter(Spin.user_id == user_id_str)
            )

            reset_time = get_spin_blocks_reset_time(db)

            if reset_time is not None:
                last_spin_query = last_spin_query.filter(
                    Spin.datetime >= reset_time
                )

            last_spin = (
                last_spin_query
                .order_by(Spin.datetime.desc())
                .first()
            )

            must_use_bonus_spin = False

            if last_spin and not is_admin:
                cooldown_until = last_spin.datetime + datetime.timedelta(
                    days=SPIN_COOLDOWN_DAYS
                )

                if now < cooldown_until:
                    bonus_count = get_unused_referral_spins_count(
                        db=db,
                        user_id=user_id_str,
                    )

                    if bonus_count <= 0:
                        time_left = cooldown_until - now

                        return JSONResponse(
                            {
                                "prize": last_spin.prize,
                                "sector_index": PRANK_SECTOR_INDEX
                                if is_prank_user
                                else 3,
                                "repeat": True,
                                "message": (
                                    "Ви вже крутили колесо. "
                                    f"Наступна спроба через {format_time_left(time_left)}.\n\n"
                                    "Або запросіть друга та отримайте додатковий спін 🎁"
                                ),
                            }
                        )

                    must_use_bonus_spin = True

            if is_prank_user and not is_admin:
                if must_use_bonus_spin:
                    bonus_used = use_referral_bonus_spin(
                        db=db,
                        user_id=user_id_str,
                    )

                    if not bonus_used:
                        return JSONResponse(
                            {
                                "prize": "Нічого",
                                "sector_index": 3,
                                "repeat": True,
                                "message": "Бонусний спін не знайдено. Спробуй ще раз.",
                            }
                        )

                row = Spin(
                    username=str(username),
                    user_id=user_id_str,
                    prize=PRANK_TEXT,
                )

                db.add(row)
                db.commit()
                db.refresh(row)

                await notify_admins(
                    lead=lead,
                    prize=PRANK_TEXT,
                    sector_index=PRANK_SECTOR_INDEX,
                    user_id_str=user_id_str,
                    is_admin=False,
                    is_prank=True,
                    used_bonus_spin=must_use_bonus_spin,
                )

                return JSONResponse(
                    {
                        "prize": PRANK_TEXT,
                        "sector_index": PRANK_SECTOR_INDEX,
                        "repeat": False,
                        "message": "",
                    }
                )

            # Вибір і запис результату захищені глобальним lock,
            # щоб подарунки не списались неправильно при одночасних прокрутках.
            async with PRIZE_DISTRIBUTION_LOCK:
                if must_use_bonus_spin:
                    bonus_used = use_referral_bonus_spin(
                        db=db,
                        user_id=user_id_str,
                    )

                    if not bonus_used:
                        return JSONResponse(
                            {
                                "prize": "Нічого",
                                "sector_index": 3,
                                "repeat": True,
                                "message": "Бонусний спін не знайдено. Спробуй ще раз.",
                            }
                        )

                real_spin_count_before = get_real_spin_count(db)

                # Адмін не рухає прогрес розіграшу.
                # Реальний користувач = наступний номер прокрутки.
                real_spin_number = real_spin_count_before + (
                    0 if is_admin else 1
                )

                if is_admin:
                    # Адмінські тестові прокрутки не займають виграшні позиції.
                    prize, sector_index = get_nothing_result()
                    selected_prize_stock = None
                else:
                    prize, sector_index, selected_prize_stock = choose_controlled_prize(
                        db=db,
                        real_spin_number=real_spin_number,
                    )

                if selected_prize_stock is not None:
                    selected_prize_stock.stock -= 1

                row = Spin(
                    username=str(username),
                    user_id=user_id_str,
                    prize=prize,
                )

                db.add(row)
                db.commit()
                db.refresh(row)

                unlocked_slots = get_unlocked_prize_slots(real_spin_number)
                awarded_prizes = get_awarded_real_prize_count(db)

            await notify_admins(
                lead=lead,
                prize=prize,
                sector_index=sector_index,
                user_id_str=user_id_str,
                is_admin=is_admin,
                is_prank=False,
                real_spin_number=real_spin_number,
                unlocked_slots=unlocked_slots,
                awarded_prizes=awarded_prizes,
                used_bonus_spin=must_use_bonus_spin,
            )

            await notify_user_win(
                user_id_str=user_id_str,
                prize=prize,
                sector_index=sector_index,
                is_prank=False,
            )

            return JSONResponse(
                {
                    "prize": prize,
                    "sector_index": sector_index,
                    "repeat": False,
                    "message": "",
                }
            )

        finally:
            db.close()

# Weekly engine. Not exposed to production until the redesign branch is merged.
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import parse_qsl
from config import BOT_TOKEN, WEEKLY_PRIZES
from database import (
    WeeklyGift, WeeklyCoupon, ReferralBonus, AppSetting,
    ensure_weekly_campaign, weekly_campaign_bounds,
)

def verified_user(init_data):
    try:
        pairs = parse_qsl(init_data, strict_parsing=True)
        fields = dict(pairs)
        if len(fields) != len(pairs):
            return None
        signature = fields.pop("hash")
        check = "\n".join(f"{k}={v}" for k,v in sorted(fields.items()))
        key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
        age = time.time() - int(fields["auth_date"])
        if not hmac.compare_digest(signature, expected) or not -60 <= age <= 86400:
            return None
        return str(json.loads(fields["user"])["id"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None

def rejected(message):
    return JSONResponse({"prize": None, "sector_index": None, "repeat": True, "message": message})


_beta_notification_tasks = set()
_beta_notification_limit = asyncio.Semaphore(4)

async def deliver_beta_notifications(uid, notice):
    async with _beta_notification_limit:
        bot, _ = get_bot_and_dispatcher()
        async def send(target, message):
            try:
                await asyncio.wait_for(bot.send_message(int(target), message), timeout=15)
            except Exception:
                logging.exception("Beta notification failed for %s", target)
        await asyncio.gather(send(uid, "ТЕСТ: результат прокрутки. Реальний приз або купон не видається."), *(send(aid, notice) for aid in ADMINS))


def compact_notice(lead, heading, prize, extra=""):
    from html import escape
    safe = lambda value: escape(str(value or "—"))
    username = "@" + str(lead.username).lstrip("@") if lead.username else "—"
    return f"<b>{safe(heading)}</b>\n\nІмʼя: {safe(lead.name)}\nТелефон: {safe(lead.phone)}\nTelegram: {safe(username)}\nTelegram ID: {safe(lead.user_id)}\n\n<b>Результат: {safe(prize)}</b>\n{safe(extra)}\nЗаявка: №{lead.id}"

async def send_admin_notice(notice):
    bot, _ = get_bot_and_dispatcher()
    async def send(aid):
        try:
            await asyncio.wait_for(bot.send_message(int(aid), notice), timeout=15)
        except Exception:
            logging.exception("Admin notification failed")
    await asyncio.gather(*(send(aid) for aid in ADMINS))

def queue_admin_notice(notice):
    task = asyncio.create_task(send_admin_notice(notice))
    _beta_notification_tasks.add(task)
    task.add_done_callback(_beta_notification_tasks.discard)

@router.post("/spin")
async def weekly_spin(request: Request):
    data = await request.json()
    uid = verified_user(data.get("initData", ""))
    if uid is None:
        logging.warning("Spin rejected: invalid or expired Telegram initData")
        return rejected("Відкрий колесо через Telegram ще раз.")
    admin = int(uid) in ADMINS
    subscribed = await check_channel_subscription(uid, admin)
    if subscribed is None:
        return rejected("Telegram тимчасово не підтвердив підписку. Натисни «Крутити» ще раз.")
    if not subscribed:
        logging.info("Spin rejected: channel membership absent for %s", uid)
        return rejected("Спочатку підпишись на канал. Якщо вже підписався, повернись у бот і натисни «Я підписався».")
    async with PRIZE_DISTRIBUTION_LOCK:
        db = SessionLocal()
        try:
            now = datetime.datetime.utcnow()
            beta = db.query(AppSetting).filter_by(key="beta_session").first()
            if beta:
                session = json.loads(beta.value)
                if now < datetime.datetime.fromisoformat(session["ends"]):
                    if session["users"] and uid not in session["users"] and not admin:
                        return rejected("Зараз триває закритий тест.")
                    if db.bind.dialect.name == "postgresql":
                        from sqlalchemy import text
                        db.execute(text("SELECT pg_advisory_xact_lock(72419302)"))
                    test_key = f"beta_spin:{session['id']}:{uid}"
                    if db.query(AppSetting).filter_by(key=test_key).first():
                        return rejected("Тестову прокрутку вже використано.")
                    if not db.query(Lead).filter_by(user_id=uid).first():
                        return rejected("Спочатку пройди реєстрацію.")
                    sector = secrets.randbelow(6)
                    db.add(AppSetting(key=test_key,value=str(sector)))
                    db.commit()
                    from html import escape
                    from zoneinfo import ZoneInfo
                    lead = db.query(Lead).filter_by(user_id=uid).first()
                    username = escape(str(lead.username or "без username"))
                    prize_name = escape(next(p["prize"] for p in WEEKLY_PRIZES if p["sector_index"] == sector))
                    count = db.query(AppSetting).filter(AppSetting.key.like(f"beta_spin:{session['id']}:%")).count()
                    local_time = now.replace(tzinfo=datetime.timezone.utc).astimezone(ZoneInfo("Europe/Kyiv")).strftime("%H:%M:%S")
                    notice = compact_notice(lead, f"🧪 Тестова прокрутка №{count}", next(p["prize"] for p in WEEKLY_PRIZES if p["sector_index"] == sector), "⚠️ Тестовий виграш")
                    task = asyncio.create_task(deliver_beta_notifications(uid, notice))
                    _beta_notification_tasks.add(task)
                    task.add_done_callback(_beta_notification_tasks.discard)
                    return JSONResponse({"prize":"ТЕСТ — без реального виграшу","sector_index":sector,"repeat":False,"message":"Тестова прокрутка"})
            paused = db.query(AppSetting).filter_by(key="weekly_paused").first()
            if paused and paused.value == "1" and not admin:
                return rejected("Розіграш тимчасово призупинено.")
            key, start, end = weekly_campaign_bounds(now)
            if not admin and not start <= now < end:
                return rejected("Розіграш щоп’ятниці з 09:00 до 20:00 за Києвом.")
            lead = db.query(Lead).filter_by(user_id=uid).first()
            if lead is None:
                return rejected("Спочатку пройди реєстрацію.")
            if admin:
                p = secrets.choice(WEEKLY_PRIZES)
                return JSONResponse({"prize":p["prize"], "sector_index":p["sector_index"], "repeat":False, "message":"Тест адміністратора"})
            campaign = ensure_weekly_campaign(db, now)
            prior = db.query(Spin).filter(Spin.user_id == uid, Spin.datetime >= start, Spin.datetime < end).first()
            bonus = None
            if prior:
                bonus = db.query(ReferralBonus).filter_by(referrer_user_id=uid,is_used=False).order_by(ReferralBonus.id).with_for_update().first()
                if bonus is None:
                    return rejected("Основну прокрутку використано. Запроси друга для бонусної спроби.")
            gift = None
            if not db.query(WeeklyGift).filter_by(campaign_key=key,awarded_user_id=uid).first():
                gift = db.query(WeeklyGift).filter(WeeklyGift.campaign_key == key, WeeklyGift.awarded_user_id.is_(None), WeeklyGift.unlock_at <= now).order_by(WeeklyGift.unlock_at).with_for_update().first()
            coupon = None
            if gift:
                sector = gift.sector_index
                gift.awarded_user_id = uid
                gift.awarded_at = now
            else:
                if db.query(WeeklyCoupon).filter_by(campaign_key=key,user_id=uid).first():
                    if bonus:
                        bonus.is_used = True
                        bonus.used_at = now
                        db.add(Spin(username=lead.username,user_id=uid,prize="Без повторного купона",datetime=now))
                        db.commit()
                        count = db.query(Spin).filter(Spin.datetime >= start, Spin.datetime < end).count()
                        queue_admin_notice(compact_notice(lead, f"🔄 Бонусна прокрутка №{count}", "Без нового виграшу", "Купон уже отримано"))
                    return rejected("Цього разу подарунок не випав. Купон уже отримано.")
                if not campaign.coupon_sequence or campaign.coupon_cursor >= len(campaign.coupon_sequence):
                    seq = ["4"]*3 + ["2"]*7
                    secrets.SystemRandom().shuffle(seq)
                    campaign.coupon_sequence = "".join(seq)
                    campaign.coupon_cursor = 0
                sector = int(campaign.coupon_sequence[campaign.coupon_cursor])
                setting = db.query(AppSetting).filter_by(key=f"coupon_file_{sector}").first()
                if not setting:
                    return rejected("Купони ще не завантажено. Спробуй пізніше.")
                campaign.coupon_cursor += 1
                coupon = WeeklyCoupon(campaign_key=key,user_id=uid,sector_index=sector,file_id=setting.value,issued_at=now,expires_at=start+datetime.timedelta(days=7))
                db.add(coupon)
            prize = next(p["prize"] for p in WEEKLY_PRIZES if p["sector_index"] == sector)
            if bonus:
                bonus.is_used = True
                bonus.used_at = now
            db.add(Spin(username=lead.username,user_id=uid,prize=prize,datetime=now))
            db.commit()
            count = db.query(Spin).filter(Spin.datetime >= start, Spin.datetime < end).count()
            awarded = db.query(WeeklyGift).filter(WeeklyGift.campaign_key == key, WeeklyGift.awarded_user_id.isnot(None)).count()
            heading = f"🏆 ПЕРЕМОЖЕЦЬ №{count}" if gift else f"🌀 Нова прокрутка №{count}"
            queue_admin_notice(compact_notice(lead, heading, prize, f"🎡 Спроба: {'бонусна' if bonus else 'звичайна'}\n📊 Подарунків: {awarded}/4"))
            if coupon:
                try:
                    bot, _ = get_bot_and_dispatcher()
                    await bot.send_photo(int(uid),coupon.file_id,caption=f"{prize}\\nДійсний до наступної п’ятниці, 09:00 за Києвом.")
                    coupon.delivered_at = datetime.datetime.utcnow()
                    db.commit()
                except Exception:
                    logging.exception("Coupon delivery failed")
            elif gift:
                try:
                    bot, _ = get_bot_and_dispatcher()
                    await bot.send_message(int(uid),f"Вітаємо! Твій подарунок: {prize}")

                except Exception:
                    logging.exception("Gift notification failed")
            return JSONResponse({"prize":prize,"sector_index":sector,"repeat":False,"message":""})
        except Exception:
            db.rollback()
            logging.exception("Weekly spin failed")
            return rejected("Сталася помилка. Спробуй пізніше.")
        finally:
            db.close()
