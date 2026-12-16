import os

APP_BASE_URL = os.getenv(
    "APP_BASE_URL",
    "https://soska-wheel-app-production.up.railway.app",
)

BOT_TOKEN = os.getenv("BOT_TOKEN")

WEBAPP_URL = os.getenv(
    "WEBAPP_URL",
    f"{APP_BASE_URL}/static/index.html?v=43",
)

ADMINS: set[int] = {
    5480082089,
    945642666,
}

CHANNEL_USERNAME = "@soska_bar"
CHANNEL_URL = "https://t.me/soska_bar"

SPIN_COOLDOWN_DAYS = 7

# Ліміт друзів, за яких можна отримати бонусні спіни за день
REFERRAL_DAILY_LIMIT = int(
    os.getenv("REFERRAL_DAILY_LIMIT", "5")
)

# Максимальна очікувана кількість учасників
EXPECTED_PARTICIPANTS = 1000

# Режим видачі подарунків:
# controlled = подарунки відкриваються на конкретних прокрутках
PRIZE_MODE = os.getenv(
    "PRIZE_MODE", "controlled"
).strip().lower()

# У controlled-режимі випадковий шанс не використовується
WIN_CHANCE_PERCENT = float(
    os.getenv("WIN_CHANCE_PERCENT", "0")
)

# Версія призового фонду
PRIZE_POOL_VERSION = os.getenv(
    "PRIZE_POOL_VERSION",
    "five-prizes-1000-participants-v16",
)

# 5 подарунків на 1000 учасників.
# Виграшні позиції випадково розподілені в діапазоні 1–1000.
PRIZE_UNLOCK_SPINS = [
    265,
    390,
    483,
    935,
    936,
]

# 4 грудня 2026 року о 09:00 за Києвом (UTC+2)
CAMPAIGN_START_AT_UTC = "2026-12-04T07:00:00"

# Завершення розіграшу: 4 грудня 2026 року о 21:00 за Києвом (UTC+2)
CAMPAIGN_END_AT_UTC = "2026-12-04T19:00:00"

# ПОРЯДОК СЕКТОРІВ — ЯК У wheel.js
#
# 0 — Vaporesso XROS Mini
# 1 — OXVA XLIM GO KIT
# 2 — POD Система IBAR Smart Pod Carbon
# 3 — Нічого
# 4 — Vaporesso XROS 5 MINI
# 5 — OXVA XLIM GO Lite

PRIZES_ = [
    {
        "sector_index": 0,
        "prize": "Vaporesso XROS Mini",
        "stock": 3,
        "weight": 1,
    },
    {
        "sector_index": 1,
        "prize": "OXVA XLIM GO KIT",
        "stock": 0,
        "weight": 1,
    },
    {
        "sector_index": 2,
        "prize": "POD Система IBAR Smart Pod Carbon",
        "stock": 0,
        "weight": 1,
    },
    {
        "sector_index": 3,
        "prize": "Нічого",
        "stock": None,
        "weight": 50,
    },
    {
        "sector_index": 4,
        "prize": "Vaporesso XROS 5 MINI",
        "stock": 0,
        "weight": 1,
    },
    {
        "sector_index": 5,
        "prize": "OXVA XLIM GO Lite",
        "stock": 2,
        "weight": 1,
    },
]

# Список prank-користувачів очищений
PRANK_USER_IDS: set[int] = set()

PRANK_TEXT = "Хахах, попався шпіоніро ))"

# Сектор «Нічого» має індекс 3
PRANK_SECTOR_INDEX = 3

# Weekly redesign configuration (not activated until the new spin engine is ready).
WEEKLY_TIMEZONE = "Europe/Kyiv"
WEEKLY_WEEKDAY = 4
WEEKLY_START_HOUR = 9
WEEKLY_END_HOUR = 20
WEEKLY_COUPON_POD_PERCENT = 30
WEEKLY_COUPON_LIQUID_PERCENT = 70
WEEKLY_PRIZES = [
    {"sector_index": 0, "prize": "Vaporesso XROS Mini", "stock": 1},
    {"sector_index": 1, "prize": "OXVA XLIM GO KIT", "stock": 1},
    {"sector_index": 2, "prize": "Знижка −30% на рідину", "stock": None},
    {"sector_index": 3, "prize": "OXVA XLIM PRO 4", "stock": 1},
    {"sector_index": 4, "prize": "Знижка −20% на POD", "stock": None},
    {"sector_index": 5, "prize": "Vaporesso XROS 5 MINI", "stock": 1},
]
