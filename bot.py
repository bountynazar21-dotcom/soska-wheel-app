import logging
import datetime

from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
    ReplyKeyboardRemove,
)
from aiogram.exceptions import TelegramAPIError

from database import (
    SessionLocal,
    Lead,
    Spin,
    add_referral_bonus,
    get_unused_referral_spins_count,
    get_spin_blocks_reset_time,
    reset_all_registrations,
    set_spin_blocks_reset_time,
)
from config import (
    BOT_TOKEN,
    WEBAPP_URL,
    CHANNEL_USERNAME,
    CHANNEL_URL,
    SPIN_COOLDOWN_DAYS,
    ADMINS,
)

bot: Bot | None = None
dp: Dispatcher | None = None

router = Router()


class Registration(StatesGroup):
    waiting_for_name = State()
    waiting_for_phone = State()


def is_admin_user(user_id: int | str | None) -> bool:
    if user_id is None:
        return False

    user_id_str = str(user_id)

    if not user_id_str.isdigit():
        return False

    return int(user_id_str) in ADMINS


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


def get_referral_link(user_id: str | int) -> str:
    return f"https://t.me/s0ska_bar_bot?start=ref_{user_id}"


def build_webapp_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎡 Відкрити колесо фортуни",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ]
        ]
    )


def build_subscribe_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📢 Підписатися на канал",
                    url=CHANNEL_URL,
                )
            ],
            [
                InlineKeyboardButton(
                    text="✅ Я підписався",
                    callback_data="check_subscription",
                )
            ],
        ]
    )


async def is_user_subscribed(bot: Bot, user_id: int) -> bool:
    if is_admin_user(user_id):
        return True

    try:
        member = await bot.get_chat_member(CHANNEL_USERNAME, user_id)

        return member.status in (
            "member",
            "administrator",
            "creator",
            "restricted",
        )

    except TelegramAPIError as e:
        logging.error(f"Subscription check failed for user {user_id}: {e}")
        return False


def get_active_cooldown(user_id):
    from database import weekly_campaign_bounds
    if is_admin_user(user_id):
        return None
    now = datetime.datetime.utcnow()
    _, start, end = weekly_campaign_bounds(now)
    if not start <= now < end:
        return None
    db = SessionLocal()
    try:
        prior = db.query(Spin).filter(Spin.user_id == str(user_id), Spin.datetime >= start, Spin.datetime < end).first()
        return start + datetime.timedelta(days=7) - now if prior else None
    finally:
        db.close()


def has_bonus_spin(user_id: str | int | None) -> bool:
    if user_id is None:
        return False

    db = SessionLocal()

    try:
        return get_unused_referral_spins_count(db, str(user_id)) > 0
    finally:
        db.close()


def can_user_try_spin(user_id: str | int | None) -> tuple[bool, datetime.timedelta | None]:
    """
    True — користувач може перейти до колеса.
    False — активний cooldown і немає бонусного спіну.
    """

    cooldown_left = get_active_cooldown(user_id)

    if cooldown_left is None:
        return True, None

    if has_bonus_spin(user_id):
        return True, None

    return False, cooldown_left


def parse_referrer_id(message: Message) -> str | None:
    """
    Парсить deep-link:
    /start ref_5480082089
    """

    text = message.text or ""
    parts = text.split(maxsplit=1)

    if len(parts) < 2:
        return None

    payload = parts[1].strip()

    if not payload.startswith("ref_"):
        return None

    referrer_id = payload.replace("ref_", "", 1).strip()

    if not referrer_id.isdigit():
        return None

    return referrer_id


@router.message(F.text == "/reset_registrations")
async def reset_registrations_command(message: Message) -> None:
    if not is_admin_user(message.from_user.id):
        await message.answer("Немає доступу.")
        return

    db = SessionLocal()

    try:
        deleted_count = reset_all_registrations(db)
    except Exception as e:
        logging.error(f"Failed to reset registrations: {e}")
        await message.answer("❌ Не вдалося скинути реєстрації.")
        return
    finally:
        db.close()

    await message.answer(
        "✅ Реєстрації скинуто до 0.\n\n"
        f"Видалено реєстрацій: {deleted_count}"
    )


@router.message(F.text == "/reset_spin_blocks")
async def reset_spin_blocks_command(message: Message) -> None:
    if not is_admin_user(message.from_user.id):
        await message.answer("Немає доступу.")
        return

    db = SessionLocal()

    try:
        reset_time = set_spin_blocks_reset_time(db)
    except Exception as e:
        logging.error(f"Failed to reset spin blocks: {e}")
        await message.answer("❌ Не вдалося скинути блокування прокруток.")
        return
    finally:
        db.close()

    await message.answer(
        "✅ Блокування прокруток скинуто.\n\n"
        "Тепер усі користувачі можуть одразу крутити колесо знову.\n"
        f"Час скидання: {reset_time.isoformat()} UTC"
    )



@router.message(F.text.startswith("/test_start"))
async def beta_start(message: Message, state: FSMContext):
    import json
    import secrets
    from database import AppSetting
    if not is_admin_user(message.from_user.id):
        return
    users = list(dict.fromkeys((message.text or "").split()[1:]))
    if len(users) > 20 or not all(u.isdigit() for u in users):
        await message.answer("Формат: /test_start (відкритий тест) або /test_start ID1 ID2")
        return
    await state.clear()
    session = {"id":secrets.token_hex(8),"users":users,"ends":(datetime.datetime.utcnow()+datetime.timedelta(minutes=30)).isoformat()}
    db = SessionLocal()
    try:
        row = db.query(AppSetting).filter_by(key="beta_session").first()
        if row:
            row.value = json.dumps(session)
        else:
            db.add(AppSetting(key="beta_session",value=json.dumps(session)))
        db.commit()
    finally:
        db.close()
    await message.answer(f"Тест відкрито на 30 хвилин. Режим: {len(users) if users else 'відкритий'}. Реальних призів немає.")

@router.message(F.text == "/test_stop")
async def beta_stop(message: Message):
    import json
    from database import AppSetting
    if not is_admin_user(message.from_user.id):
        return
    db = SessionLocal()
    try:
        row = db.query(AppSetting).filter_by(key="beta_session").first()
        if row:
            session = json.loads(row.value)
            session["ends"] = datetime.datetime.utcnow().isoformat()
            row.value = json.dumps(session)
            db.commit()
    finally:
        db.close()
    await message.answer("Тест завершено.")

@router.message(F.text == "/test_stats")
async def beta_stats(message: Message):
    import json
    from database import AppSetting
    if not is_admin_user(message.from_user.id):
        return
    db = SessionLocal()
    try:
        row = db.query(AppSetting).filter_by(key="beta_session").first()
        if not row:
            result = "Тест ще не створено."
        else:
            session = json.loads(row.value)
            count = db.query(AppSetting).filter(AppSetting.key.like(f"beta_spin:{session['id']}:%")).count()
            result = f"Тестових прокруток: {count}. Учасників у списку: {len(session['users'])}."
    finally:
        db.close()
    await message.answer(result)



@router.message(F.text.in_({"/stats", "/today", "/winners", "/coupons", "/health"}))
async def admin_reports(message: Message):
    if not is_admin_user(message.from_user.id):
        return
    from database import WeeklyGift, WeeklyCoupon, AppSetting, weekly_campaign_bounds
    from sqlalchemy import text
    from html import escape
    key, start, end = weekly_campaign_bounds()
    db = SessionLocal()
    try:
        command = message.text
        spins = db.query(Spin).filter(Spin.datetime >= start, Spin.datetime < end)
        gifts = db.query(WeeklyGift).filter_by(campaign_key=key)
        coupons = db.query(WeeklyCoupon).filter_by(campaign_key=key)
        if command == "/stats":
            result = f"📊 Загальна статистика\nРеєстрацій: {db.query(Lead).count()}\nРеальних прокруток: {db.query(Spin).count()}"
        elif command == "/today":
            result = f"📅 Розіграш {key}\nПрокруток: {spins.count()}\nУчасників: {spins.with_entities(Spin.user_id).distinct().count()}\nПодарунків: {gifts.filter(WeeklyGift.awarded_user_id.isnot(None)).count()}/4\nКупонів: {coupons.count()}"
        elif command == "/winners":
            rows = gifts.filter(WeeklyGift.awarded_user_id.isnot(None)).all()
            from config import WEEKLY_PRIZES
            names = {p["sector_index"]:p["prize"] for p in WEEKLY_PRIZES}
            result = "🏆 Переможці\n" + ("\n".join(f"{escape(names.get(g.sector_index, '?'))}: {g.awarded_user_id}" for g in rows) or "Поки немає")
        elif command == "/coupons":
            result = f"🎟 Купони {key}\nPOD: {coupons.filter_by(sector_index=4).count()}\nРідина: {coupons.filter_by(sector_index=2).count()}\nНе підтверджено доставку: {coupons.filter(WeeklyCoupon.delivered_at.is_(None)).count()}"
        else:
            db.execute(text("SELECT 1"))
            paused = db.query(AppSetting).filter_by(key="weekly_paused").first()
            result = f"🖥 Бот відповідає\nБаза даних: OK\nРозіграш: {'пауза' if paused and paused.value == '1' else 'дозволено за графіком'}"
    except Exception:
        logging.exception("Admin report failed")
        result = "Не вдалося отримати статистику."
    finally:
        db.close()
    await message.answer(result)


@router.message(F.text.in_({"/pause", "/resume"}))
async def admin_pause(message: Message):
    if not is_admin_user(message.from_user.id):
        return
    if message.text == "/pause":
        await message.answer("Призупинити реальний розіграш?", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Підтвердити", callback_data="weekly_pause_confirm"), InlineKeyboardButton(text="Скасувати", callback_data="weekly_pause_cancel")]]))
    else:
        await set_weekly_pause(False)
        await message.answer("Розіграш відновлено за звичайним графіком.")

async def set_weekly_pause(paused):
    from database import AppSetting
    db = SessionLocal()
    try:
        row = db.query(AppSetting).filter_by(key="weekly_paused").first()
        if row is None:
            db.add(AppSetting(key="weekly_paused", value="1" if paused else "0"))
        else:
            row.value = "1" if paused else "0"
        db.commit()
    finally:
        db.close()

@router.callback_query(F.data.in_({"weekly_pause_confirm", "weekly_pause_cancel"}))
async def admin_pause_confirm(callback: CallbackQuery):
    if not is_admin_user(callback.from_user.id):
        await callback.answer("Немає доступу.", show_alert=True)
        return
    if callback.data == "weekly_pause_confirm":
        await set_weekly_pause(True)
        await callback.message.edit_text("Реальний розіграш призупинено.")
    else:
        await callback.message.edit_text("Скасовано.")
    await callback.answer()


@router.message(F.text == "/export")
async def admin_export(message: Message):
    if not is_admin_user(message.from_user.id):
        return
    import asyncio
    from io import BytesIO
    from aiogram.types import BufferedInputFile
    def build():
        from openpyxl import Workbook
        from database import WeeklyGift, WeeklyCoupon
        db = SessionLocal()
        try:
            wb = Workbook()
            wb.remove(wb.active)
            for title, model, fields in [
                ("Реєстрації", Lead, ["id","user_id","username","name","phone","datetime"]),
                ("Прокрутки", Spin, ["id","user_id","username","prize","datetime"]),
                ("Подарунки", WeeklyGift, ["campaign_key","sector_index","awarded_user_id","awarded_at"]),
                ("Купони", WeeklyCoupon, ["campaign_key","user_id","sector_index","issued_at","expires_at","delivered_at"]),
            ]:
                ws = wb.create_sheet(title)
                ws.append(fields)
                for row in db.query(model).yield_per(500):
                    ws.append([getattr(row, field) for field in fields])
                    for cell in ws[ws.max_row]:
                        if isinstance(cell.value, str):
                            cell.data_type = "s"
                ws.freeze_panes = "A2"
                ws.auto_filter.ref = ws.dimensions
            output = BytesIO()
            wb.save(output)
            return output.getvalue()
        finally:
            db.close()
    try:
        data = await asyncio.to_thread(build)
        await message.answer_document(BufferedInputFile(data, filename="soska_statistics.xlsx"))
    except Exception:
        logging.exception("Excel export failed")
        await message.answer("Не вдалося сформувати Excel.")

@router.message(CommandStart(ignore_case=True))
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()

    user_id = str(message.from_user.id)
    referrer_id = parse_referrer_id(message)

    if referrer_id and referrer_id != user_id:
        await state.update_data(referrer_id=referrer_id)

    can_try, cooldown_left = can_user_try_spin(user_id)

    if not can_try and cooldown_left:
        referral_link = get_referral_link(user_id)

        await message.answer(
            "Ти вже крутив колесо 🎡\n"
            f"Наступна спроба буде доступна через {format_time_left(cooldown_left)}.\n\n"
            "Але ти можеш отримати додатковий спін 👇\n"
            "Запроси друга за своїм посиланням. Коли він пройде реєстрацію, "
            "тобі автоматично додасться ще одна спроба.\n\n"
            f"🔗 Твоє посилання:\n{referral_link}"
        )
        return

    await message.answer(
        "Привіт! 👋\n\nНапиши, будь ласка, своє імʼя.",
        reply_markup=ReplyKeyboardRemove(),
    )

    await state.set_state(Registration.waiting_for_name)


@router.message(Registration.waiting_for_name, F.text)
async def process_name(message: Message, state: FSMContext) -> None:
    name = message.text.strip()

    if len(name) < 2:
        await message.answer("Введи, будь ласка, коректне імʼя.")
        return

    await state.update_data(name=name)

    await message.answer(
        "Супер! ✨\nТепер напиши, будь ласка, номер телефону у форматі +380..."
    )

    await state.set_state(Registration.waiting_for_phone)


@router.message(Registration.waiting_for_phone, F.text)
async def process_phone(message: Message, state: FSMContext, bot: Bot) -> None:
    phone = message.text.strip()

    if len(phone) < 10:
        await message.answer("Введи, будь ласка, коректний номер телефону.")
        return

    user_id = str(message.from_user.id)

    can_try, cooldown_left = can_user_try_spin(user_id)

    if not can_try and cooldown_left:
        await state.clear()

        referral_link = get_referral_link(user_id)

        await message.answer(
            "Ти вже крутив колесо 🎡\n"
            f"Наступна спроба буде доступна через {format_time_left(cooldown_left)}.\n\n"
            "Але ти можеш отримати додатковий спін за запрошеного друга 👇\n"
            f"🔗 Твоє посилання:\n{referral_link}"
        )
        return

    data = await state.get_data()
    name = data.get("name") or "-"
    referrer_id = data.get("referrer_id")

    username = (
        message.from_user.username
        or f"{message.from_user.first_name or ''} {message.from_user.last_name or ''}".strip()
        or "user"
    )

    db = SessionLocal()
    referral_bonus_added = False

    try:
        existing_lead = (
            db.query(Lead)
            .filter(Lead.user_id == user_id)
            .first()
        )

        is_new_lead = existing_lead is None

        if existing_lead:
            existing_lead.username = str(username)
            existing_lead.name = str(name)
            existing_lead.phone = str(phone)
        else:
            lead = Lead(
                username=str(username),
                user_id=user_id,
                name=str(name),
                phone=str(phone),
            )
            db.add(lead)

        db.commit()

        # Бонус нараховується тільки якщо це новий користувач,
        # який прийшов по реферальному посиланню.
        if is_new_lead and referrer_id:
            referral_bonus_added = add_referral_bonus(
                db=db,
                referrer_user_id=str(referrer_id),
                invited_user_id=user_id,
            )

    except Exception as e:
        logging.error(f"Failed to save lead or referral bonus: {e}")
        await message.answer("Сталася помилка. Спробуй ще раз /start")
        return

    finally:
        db.close()

    if referral_bonus_added and referrer_id:
        try:
            await bot.send_message(
                chat_id=int(referrer_id),
                text=(
                    "🎁 Тобі нараховано +1 додатковий спін!\n\n"
                    "Твій друг пройшов реєстрацію за твоїм посиланням. "
                    "Можеш знову випробувати удачу в Колесі Фортуни 🎡"
                ),
            )
        except TelegramAPIError as e:
            logging.error(f"Failed to notify referrer {referrer_id}: {e}")

    await state.clear()

    subscribed = await is_user_subscribed(bot, message.from_user.id)

    referral_link = get_referral_link(user_id)
    bonus_count = 0

    db = SessionLocal()
    try:
        bonus_count = get_unused_referral_spins_count(db, user_id)
    finally:
        db.close()

    if subscribed:
        await message.answer(
            "Все готово! 🎉\n"
            "Натискай кнопку нижче, щоб відкрити колесо фортуни:\n\n"
            f"🎁 Твої бонусні спіни: {bonus_count}\n\n"
            "Хочеш ще одну спробу? Запроси друга 👇\n"
            f"🔗 {referral_link}",
            reply_markup=build_webapp_keyboard(),
        )
    else:
        await message.answer(
            "Щоб крутити колесо, спочатку підпишись на наш Telegram-канал 👇",
            reply_markup=build_subscribe_keyboard(),
        )


@router.callback_query(F.data == "check_subscription")
async def check_subscription_callback(callback: CallbackQuery, bot: Bot) -> None:
    user_id = str(callback.from_user.id)

    can_try, cooldown_left = can_user_try_spin(user_id)

    if not can_try and cooldown_left:
        if callback.message:
            referral_link = get_referral_link(user_id)

            await callback.message.answer(
                "Ти вже крутив колесо 🎡\n"
                f"Наступна спроба буде доступна через {format_time_left(cooldown_left)}.\n\n"
                "Але ти можеш отримати додатковий спін за запрошеного друга 👇\n"
                f"🔗 Твоє посилання:\n{referral_link}"
            )
        return

    subscribed = await is_user_subscribed(bot, callback.from_user.id)

    if subscribed:
        await callback.answer("Підписку підтверджено ✅")

        referral_link = get_referral_link(user_id)

        db = SessionLocal()
        try:
            bonus_count = get_unused_referral_spins_count(db, user_id)
        finally:
            db.close()

        if callback.message:
            await callback.message.answer(
                "Підписку підтверджено ✅\n"
                "Тепер можеш крутити колесо:\n\n"
                f"🎁 Твої бонусні спіни: {bonus_count}\n\n"
                "Хочеш ще одну спробу? Запроси друга 👇\n"
                f"🔗 {referral_link}",
                reply_markup=build_webapp_keyboard(),
            )
    else:
        await callback.answer(
            "Підписку ще не знайдено. Підпишись на канал і натисни ще раз.",
            show_alert=True,
        )


@router.message(Registration.waiting_for_phone)
async def phone_required(message: Message) -> None:
    await message.answer("Будь ласка, надішли номер телефону текстом ☎️")


def get_bot_and_dispatcher() -> tuple[Bot, Dispatcher]:
    global bot, dp

    if bot is None or dp is None:
        if not BOT_TOKEN:
            raise RuntimeError("BOT_TOKEN is not set")

        bot = Bot(BOT_TOKEN, parse_mode="HTML")
        dp = Dispatcher()
        dp.include_router(router)

    return bot, dp



async def configure_command_menu(bot_obj):
    from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault
    await bot_obj.set_my_commands([BotCommand(command="start", description="Запустити бота")], scope=BotCommandScopeDefault())
    commands = [BotCommand(command=name, description=description) for name, description in [["start","Запустити бота"],["stats","Загальна статистика"],["today","Поточний розіграш"],["winners","Список переможців"],["coupons","Статистика купонів"],["coupon_pod","Завантажити купон POD"],["coupon_liquid","Завантажити купон на рідину"],["export","Експорт Excel"],["pause","Призупинити розіграш"],["resume","Відновити розіграш"],["test_start","Запустити тестування"],["test_stop","Завершити тестування"],["test_stats","Статистика тестування"],["health","Технічний стан бота"]]]
    for admin_id in ADMINS:
        try:
            await bot_obj.set_my_commands(commands, scope=BotCommandScopeChat(chat_id=int(admin_id)))
        except TelegramAPIError:
            logging.exception("Cannot configure admin command menu")

async def run_bot():
    bot_obj, dp_obj = get_bot_and_dispatcher()

    try:
        try:
            await configure_command_menu(bot_obj)
        except TelegramAPIError:
            logging.exception("Cannot configure command menu")
        await dp_obj.start_polling(bot_obj)

    except TelegramAPIError as e:
        logging.error(f"Polling error: {e}")


async def shutdown_bot():
    global bot

    if bot:
        await bot.session.close()

class CouponUpload(StatesGroup):
    waiting_photo = State()

@router.message(F.text.in_({"/coupon_pod", "/coupon_liquid"}))
async def coupon_upload_start(message: Message, state: FSMContext):
    if not is_admin_user(message.from_user.id):
        return
    await state.set_state(CouponUpload.waiting_photo)
    await state.update_data(coupon_sector=4 if message.text == "/coupon_pod" else 2)
    await message.answer("Надішли фото купона.")

@router.message(CouponUpload.waiting_photo, F.photo)
async def coupon_upload_photo(message: Message, state: FSMContext):
    from database import AppSetting
    if not is_admin_user(message.from_user.id):
        return
    data = await state.get_data()
    key = f"coupon_file_{data['coupon_sector']}"
    db = SessionLocal()
    try:
        row = db.query(AppSetting).filter_by(key=key).first()
        if row is None:
            db.add(AppSetting(key=key,value=message.photo[-1].file_id))
        else:
            row.value = message.photo[-1].file_id
        db.commit()
    finally:
        db.close()
    await state.clear()
    await message.answer("Купон збережено для наступних видач.")
