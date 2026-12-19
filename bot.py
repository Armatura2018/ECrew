from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import logging
import os
import re
import secrets
import sqlite3
import time
import unicodedata
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
import discord
from discord import app_commands
from discord.ext import commands, tasks

# ============================================================
# ZTech ModMail / Shop Support Bot
# Version 12 | Python 3.11+ | discord.py 2.x | SQLite in Bothost /app/data
# ============================================================

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("ztech")


def env_int(name: str, default: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Environment variable {name} must be an integer") from exc


TOKEN = os.getenv("BOT_TOKEN") or os.getenv("DISCORD_BOT_TOKEN") or os.getenv("DISCORD_TOKEN")
GUILD_ID = env_int("GUILD_ID")
TICKETS_CATEGORY_ID = env_int("TICKETS_CATEGORY_ID")
STAFF_ROLE_ID = env_int("STAFF_ROLE_ID")
PRODUCTS_ADMIN_CHANNEL_ID = env_int("PRODUCTS_ADMIN_CHANNEL_ID")
LOG_CHANNEL_ID = env_int("LOG_CHANNEL_ID")

CUSTOM_EMOJI = os.getenv("CUSTOM_EMOJI", "💠").strip() or "💠"
# Automatic DM reactions are intentionally disabled. Customer messages should
# start or continue the support flow, not trigger reaction API requests.
REACT_TO_DMS = False
BRAND_LOGO_URL = os.getenv("BRAND_LOGO_URL", "").strip()

# Roblox OAuth (register an app in Roblox Creator Dashboard and configure an
# HTTPS redirect URL pointing to this bot's public callback endpoint).
ROBLOX_CLIENT_ID = os.getenv("ROBLOX_CLIENT_ID", "").strip()
ROBLOX_CLIENT_SECRET = os.getenv("ROBLOX_CLIENT_SECRET", "").strip()
ROBLOX_REDIRECT_URI = os.getenv("ROBLOX_REDIRECT_URI", "").strip()
# Bothost's reverse-proxy route for zetnica.bothost.tech is configured for
# port 8080. Do not inherit the generic PORT variable: on some Bothost
# templates it is set to 3000 even when the domain proxy targets 8080.
OAUTH_WEB_PORT = env_int("OAUTH_WEB_PORT", 8080)
# Secure browser downloads. Set DOWNLOAD_PUBLIC_BASE_URL to the public HTTPS
# origin assigned by Bothost (without a trailing slash), and set a long random
# DOWNLOAD_SIGNING_SECRET. The web route is served by this same aiohttp app.
DOWNLOAD_PUBLIC_BASE_URL = os.getenv("DOWNLOAD_PUBLIC_BASE_URL", "").strip().rstrip("/")
DOWNLOAD_SIGNING_SECRET = os.getenv("DOWNLOAD_SIGNING_SECRET", "").strip()
DOWNLOAD_LINK_TTL_SECONDS = 300
MAX_PRODUCT_ZIP_BYTES = 10 * 1024 * 1024

# Palette sampled from the supplied ZTech "Z" reference:
# blue -> violet -> pink -> warm orange, on a lavender background.
ZTECH_PALETTE = {
    "blue": 0x315FE2,
    "violet": 0x853DBB,
    "pink": 0xE83F9D,
    "orange": 0xFC9C61,
    "lavender": 0x8384AB,
    "outline": 0x32113F,
}
BRAND_COLOR = int(os.getenv("BRAND_COLOR", "0x913FB5"), 16)

# "channel" = customer and staff chat directly in the private ticket channel.
# "modmail" = relay customer DMs into the ticket and staff replies back to DMs.
MESSAGE_MODE = os.getenv("MESSAGE_MODE", "channel").strip().lower()
PRESENCE_ROTATION_SECONDS = 30.0
if MESSAGE_MODE not in {"channel", "modmail"}:
    raise RuntimeError("MESSAGE_MODE must be either 'channel' or 'modmail'.")

PARTNERSHIP_REQUIREMENTS = {
    "ru": os.getenv(
        "PARTNERSHIP_REQUIREMENTS_RU",
        "**Требования к партнёрству ZTech**\n"
        "• Опишите вашу компанию или проект.\n"
        "• Расскажите, какую пользу сотрудничество принесёт обеим сторонам.\n"
        "• Укажите ваши площадки, аудиторию и контакт для связи.\n"
        "• Предложения должны быть конкретными и соответствовать тематике ZTech.\n\n"
        "Нажмите кнопку ниже и отправьте заявку. Команда рассмотрит её и ответит вам.",
    ),
    "en": os.getenv(
        "PARTNERSHIP_REQUIREMENTS_EN",
        "**ZTech partnership requirements**\n"
        "• Introduce your company or project.\n"
        "• Explain the value the partnership would bring to both sides.\n"
        "• Include your platforms, audience and contact details.\n"
        "• Proposals should be specific and relevant to ZTech.\n\n"
        "Press the button below to submit your application. Our team will review it and get back to you.",
    ),
}

TEXT: dict[str, dict[str, str]] = {
    "ru": {
        "welcome_title": "Добро пожаловать в ZTech Support",
        "welcome": "Здравствуйте! Это служба поддержки ZTech. Мы поможем с вопросами по товарам, оформлением покупки, услугами и предложениями о сотрудничестве.\n\nСначала выберите язык общения — все дальнейшие шаги и ответы будут отображаться на выбранном языке.",
        "choose_type_title": "Чем команда ZTech может вам помочь?",
        "choose_type": "Выберите тему обращения в выпадающем меню ниже.\n\n**Вопрос по товару** — характеристики, совместимость, наличие или помощь с выбором.\n**Покупка товара** — переход к каталогу и выбор нужной позиции.\n**Партнёрство** — предложения о сотрудничестве с ZTech.\n**Другое** — любые вопросы, которые не подходят под перечисленные категории.\n\nПосле выбора мы покажем следующие шаги и создадим обращение в соответствующем разделе поддержки.",
        "question": "Вопрос по товару",
        "purchase": "Покупка товара",
        "partnership": "Партнёрство",
        "other": "Другое",
        "choose_category_title": "Категория товара",
        "choose_category": "Выберите раздел каталога, в котором находится нужный товар. После этого откроется список доступных позиций. Если подходящего товара пока нет, вернитесь назад или обратитесь к нашей команде через раздел «Другое».",
        "choose_product_title": "Выберите товар",
        "choose_product": "Ниже отображаются товары выбранной категории. Выберите конкретную позицию, чтобы продолжить оформление обращения. Для услуг бот дополнительно попросит описать ваш заказ, чтобы команда сразу поняла, что именно требуется.",
        "no_products": "В этой категории пока нет доступных товаров. Вернитесь назад или напишите нам позже.",
        "product_unavailable_title": "Товар временно недоступен",
        "product_unavailable_text": "К сожалению, оформление заказа на **{product}** сейчас временно приостановлено. Товар остаётся в каталоге, но принять заказ на него пока нельзя. Попробуйте выбрать другую позицию или обратитесь к команде ZTech за уточнением.",
        "product_unavailable_option": "Заказ временно отключён",
        "product_availability_updated": "Статус товара **{product}** обновлён: {status}.",
        "product_status_available": "заказы включены",
        "product_status_unavailable": "заказы выключены",
        "transcript_closed_only": "Транскрипт можно создать только после закрытия тикета командой **/close**.",
        "transcript_admin_channel_missing": "Не удалось найти текстовый канал архива транскриптов. Проверьте PRODUCTS_ADMIN_CHANNEL_ID и права бота.",
        "transcript_saved_title": "Транскрипт сохранён",
        "transcript_saved_text": "Текстовая история тикета **#{number}** сохранена в канале {channel}. [Открыть сообщение с файлом]({url}). Доступ к архиву определяется правами участников этого канала.",
        "transcript_archived": "Транскрипт тикета #{number} отправлен в канал архива.",
        "back": "Назад",
        "prev": "Предыдущая",
        "next": "Следующая",
        "apply": "Отправить заявку",
        "question_modal_title": "Вопрос по товару",
        "question_modal_label": "Опишите ваш вопрос",
        "other_modal_title": "Новое обращение",
        "other_modal_label": "Опишите ваше обращение",
        "partner_modal_title": "Заявка на партнёрство",
        "partner_modal_label": "Расскажите о вашем предложении",
        "service_modal_title": "Описание заказа",
        "service_modal_label": "Опишите, что вы хотите заказать",
        "submit_placeholder": "Введите подробности здесь...",
        "pending_title": "Заявка отправлена",
        "pending_text": "Ваша заявка успешно зарегистрирована и передана ответственным сотрудникам ZTech. Сейчас она ожидает проверки. Команда изучит предоставленную информацию и примет решение — после этого вы получите уведомление в личных сообщениях.\n\nПожалуйста, не отправляйте повторную заявку по тому же вопросу: это может замедлить рассмотрение.",
        "created_title": "Ваше обращение открыто",
        "created_text": "Ваше обращение зарегистрировано под номером **#{number}**. Для продолжения нажмите кнопку **«Открыть тикет»** ниже — она перенесёт вас в приватный канал поддержки на сервере ZTech.\n\nВ канале вы сможете общаться с представителями магазина, уточнять детали и прикреплять необходимые материалы. Пожалуйста, отправляйте дальнейшие сообщения непосредственно в созданный канал тикета.",
        "ticket_title": "Тикет создан",
        "ticket_wait": "**Ваше обращение принято в работу.**\n\nКоманда ZTech получила информацию о запросе. Пожалуйста, дождитесь ответа представителя в этом канале. Чтобы ускорить рассмотрение, сохраняйте переписку по теме обращения в одном тикете и прикладывайте дополнительные сведения здесь же.",
        "ticket_question": "Вопрос клиента",
        "ticket_product": "Товар",
        "ticket_request": "Описание запроса",
        "ticket_application": "Текст заявки",
        "open_ticket": "Открыть тикет",
        "accepted_title": "Заявка принята",
        "accepted_text": "Ваша заявка одобрена. Тикет открыт — нажмите кнопку ниже, чтобы перейти к команде ZTech.",
        "rejected_title": "Заявка отклонена",
        "rejected_text": "К сожалению, мы не можем принять это обращение или предложение. Спасибо за интерес к ZTech.",
        "closed_title": "Тикет закрыт",
        "closed_text": "Ваш тикет **#{number}** закрыт. Спасибо, что обратились в ZTech! При необходимости вы можете написать нам снова.",
        "staff_footer": "Вы общаетесь с представителем ZTech",
        "customer_footer": "Сообщение клиента · ZTech Support",
        "staff_message_footer": "Ответ представителя ZTech",
        "flow_expired": "Сессия меню истекла. Напишите боту ещё раз, чтобы начать новое обращение.",
        "server_required": "Чтобы открыть тикет, сначала вступите на сервер ZTech.",
        "already_open": "У вас уже есть активный тикет. Чтобы не разделять переписку на несколько обращений, продолжайте общение в существующем канале тикета. Ссылка на него находится в сообщении о создании обращения.",
        "pending_exists": "Ваша заявка уже находится на рассмотрении команды ZTech.",
        "staff_only": "Эта кнопка доступна только сотрудникам ZTech.",
        "ticket_not_found": "Эта команда работает только внутри тикета ZTech.",
        "admin_channel_only": "Управлять каталогом можно только в выделенном канале магазина.",
        "admin_only": "Недостаточно прав. Для управления тикетами необходима назначенная роль STAFF_ROLE.",
        "product_added": "Товар добавлен в каталог.",
        "product_removed": "Товар удалён из каталога.",
        "product_missing": "Товар не найден. Укажите точное русское или английское название.",
        "category_added": "Категория добавлена.",
        "category_removed": "Категория и её товары удалены.",
        "category_missing": "Категория не найдена.",
        "category_used": "Категория уже существует.",
        "category_in_use": "Нельзя удалить стандартную категорию, пока в ней есть товары. Сначала удалите товары.",
        "command_closed": "Тикет закрыт.",
        "command_deleted": "Тикет удалён.",
        "close_confirm_title": "Подтверждение закрытия тикета",
        "close_confirm_text": "Вы действительно хотите закрыть тикет **#{number}**? После закрытия клиент больше не сможет отправлять сообщения в этот канал. Удалить тикет можно будет отдельной командой **/delete**.",
        "close_cancelled": "Закрытие тикета отменено.",
        "close_not_open": "Сначала тикет должен быть открыт. Команда /close применяется только к открытым тикетам.",
        "delete_requires_close": "Сначала закройте тикет командой /close. Удалить можно только закрытый тикет.",
        "delete_wait": "Тикет будет удалён через 3 секунды…",
        "open_requires_closed": "Открыть можно только закрытый тикет. Удалённые и отклонённые заявки повторно открыть нельзя.",
        "command_opened": "Тикет снова открыт. Клиенту восстановлен доступ к каналу.",
        "reopened_title": "Тикет снова открыт",
        "reopened_text": "Ваш тикет **#{number}** снова открыт. Вы можете продолжить общение с командой ZTech в канале по кнопке ниже.",
        "transcript_ready": "Транскрипт подготовлен.",
        "ticket_closed_notice": "Тикет закрыт представителем ZTech.",
        "application_review": "Новая заявка ожидает решения команды ZTech.",
        "approve": "Принять",
        "reject": "Отклонить",
        "approved_staff": "Заявка принята. Клиент добавлен в тикет.",
        "rejected_staff": "Заявка отклонена. Пользователь уведомлён.",
        "ticket_details": "Сведения об обращении",
        "from_user": "От пользователя",
        "category": "Категория",
        "description": "Описание",
        "attachment": "Вложение",
        "staff_new_message": "Новое сообщение от представителя ZTech",
        "customer_new_message": "Новое сообщение от клиента",
        "language": "Русский",
    },
    "en": {
        "welcome_title": "Welcome to ZTech Support",
        "welcome": "Welcome to ZTech Customer Support. We can help with product questions, purchases, services and partnership proposals.\n\nChoose your preferred language first — the following steps and support messages will use that language.",
        "choose_type_title": "How can the ZTech team help you?",
        "choose_type": "Choose the topic of your request from the dropdown below.\n\n**Product question** — specifications, compatibility, availability or help choosing an item.\n**Purchase a product** — browse the catalog and select the item you need.\n**Partnership** — proposals for working with ZTech.\n**Other** — anything that does not fit the categories above.\n\nOnce you choose an option, we will guide you through the next steps and create the appropriate support ticket.",
        "question": "Product question",
        "purchase": "Purchase a product",
        "partnership": "Partnership",
        "other": "Other",
        "choose_category_title": "Product category",
        "choose_category": "Select the catalog section that contains the product you need. A list of available items will appear next. If you cannot find a suitable item, go back or contact our team through the Other section.",
        "choose_product_title": "Choose a product",
        "choose_product": "The products in your selected category are listed below. Choose an item to continue. For services, we will also ask you to describe the order so that our team understands exactly what you need.",
        "no_products": "There are no products in this category yet. Go back or contact us later.",
        "product_unavailable_title": "Product temporarily unavailable",
        "product_unavailable_text": "Unfortunately, ordering **{product}** is temporarily paused. The product remains visible in the catalog, but we cannot accept orders for it right now. Please choose another item or contact the ZTech team for an update.",
        "product_unavailable_option": "Ordering is temporarily disabled",
        "product_availability_updated": "Availability for **{product}** updated: {status}.",
        "product_status_available": "orders enabled",
        "product_status_unavailable": "orders disabled",
        "transcript_closed_only": "A transcript can only be created after the ticket has been closed with **/close**.",
        "transcript_admin_channel_missing": "The transcript archive text channel could not be found. Check PRODUCTS_ADMIN_CHANNEL_ID and the bot's permissions.",
        "transcript_saved_title": "Transcript saved",
        "transcript_saved_text": "The text history for ticket **#{number}** was saved in {channel}. [Open the file message]({url}). Access to the archive is controlled by that channel's permissions.",
        "transcript_archived": "Transcript for ticket #{number} was sent to the archive channel.",
        "back": "Back",
        "prev": "Previous",
        "next": "Next",
        "apply": "Submit application",
        "question_modal_title": "Product question",
        "question_modal_label": "Describe your question",
        "other_modal_title": "New request",
        "other_modal_label": "Describe your request",
        "partner_modal_title": "Partnership application",
        "partner_modal_label": "Tell us about your proposal",
        "service_modal_title": "Order details",
        "service_modal_label": "Describe what you would like to order",
        "submit_placeholder": "Enter the details here...",
        "pending_title": "Application submitted",
        "pending_text": "Your application has been registered and sent to the responsible ZTech team members for review. It is now waiting for a decision. We will notify you in this direct message once the team has reviewed the information.\n\nPlease avoid submitting the same application more than once, as duplicate requests may slow down the review process.",
        "created_title": "Your request is open",
        "created_text": "Your request has been registered as **ticket #{number}**. Press **Open ticket** below to enter your private support channel on the ZTech server.\n\nYou can communicate with the shop team, clarify details and attach relevant files in that channel. Please send any further messages directly in the ticket channel.",
        "ticket_title": "Ticket created",
        "ticket_wait": "**Your request has been received.**\n\nThe ZTech team has the information you submitted. Please wait for a representative to respond in this channel. To keep the conversation clear, please keep all updates about this request in the same ticket and attach any relevant details here.",
        "ticket_question": "Customer question",
        "ticket_product": "Product",
        "ticket_request": "Request details",
        "ticket_application": "Application text",
        "open_ticket": "Open ticket",
        "accepted_title": "Application accepted",
        "accepted_text": "Your application has been approved. The ticket is now open — use the button below to contact the ZTech team.",
        "rejected_title": "Application declined",
        "rejected_text": "Unfortunately, we are unable to accept this request or proposal. Thank you for your interest in ZTech.",
        "closed_title": "Ticket closed",
        "closed_text": "Your ticket **#{number}** has been closed. Thank you for contacting ZTech! You can message us again if you need further help.",
        "staff_footer": "You are now speaking to a ZTech representative",
        "customer_footer": "Customer message · ZTech Support",
        "staff_message_footer": "ZTech representative reply",
        "flow_expired": "This menu session has expired. DM the bot again to start a new request.",
        "server_required": "Please join the ZTech server before opening a ticket.",
        "already_open": "You already have an active ticket. To keep the conversation in one place, please continue in your existing ticket channel. The ticket link is in the message you received when it was created.",
        "pending_exists": "Your application is already being reviewed by the ZTech team.",
        "staff_only": "This button is available to ZTech staff only.",
        "ticket_not_found": "This command can only be used inside a ZTech ticket.",
        "admin_channel_only": "The catalog can only be managed in the designated shop channel.",
        "admin_only": "You do not have permission. The configured STAFF_ROLE is required to manage tickets.",
        "product_added": "Product added to the catalog.",
        "product_removed": "Product removed from the catalog.",
        "product_missing": "Product not found. Enter its exact Russian or English name.",
        "category_added": "Category added.",
        "category_removed": "Category and its products removed.",
        "category_missing": "Category not found.",
        "category_used": "That category already exists.",
        "category_in_use": "Remove the products in this category before deleting it.",
        "command_closed": "Ticket closed.",
        "command_deleted": "Ticket deleted.",
        "close_confirm_title": "Confirm ticket closure",
        "close_confirm_text": "Are you sure you want to close ticket **#{number}**? Once closed, the customer will no longer be able to send messages in this channel. You can delete it later with **/delete**.",
        "close_cancelled": "Ticket closure cancelled.",
        "close_not_open": "The ticket must be open first. Use /close only on open tickets.",
        "delete_requires_close": "Close the ticket first with /close. Only a closed ticket can be deleted.",
        "delete_wait": "This ticket will be deleted in 3 seconds…",
        "open_requires_closed": "Only a closed ticket can be reopened. Deleted and declined applications cannot be reopened.",
        "command_opened": "Ticket reopened. Customer access to the channel has been restored.",
        "reopened_title": "Ticket reopened",
        "reopened_text": "Your ticket **#{number}** has been reopened. You can continue speaking with the ZTech team using the button below.",
        "transcript_ready": "Transcript prepared.",
        "ticket_closed_notice": "The ticket was closed by a ZTech representative.",
        "application_review": "A new application is waiting for the ZTech team to review it.",
        "approve": "Accept",
        "reject": "Decline",
        "approved_staff": "Application accepted. The customer has been added to the ticket.",
        "rejected_staff": "Application declined. The user has been notified.",
        "ticket_details": "Request details",
        "from_user": "Submitted by",
        "category": "Category",
        "description": "Description",
        "attachment": "Attachment",
        "staff_new_message": "New message from the ZTech team",
        "customer_new_message": "New message from the customer",
        "language": "English",
    },
}

DEFAULT_CATEGORIES = [
    ("services", "Сервисы", "Services"),
    ("airports", "Аэропорты", "Airports"),
    ("destinations", "Направления", "Destinations"),
    ("assets", "Ассеты", "Assets"),
]


def tr(lang: str, key: str, **kwargs: Any) -> str:
    lang = "en" if lang == "en" else "ru"
    return TEXT[lang].get(key, key).format(**kwargs)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def make_embed(
    lang: str,
    title: str,
    description: str,
    *,
    footer_key: str | None = None,
    footer_text: str | None = None,
    color: int | None = None,
) -> discord.Embed:
    """Use native Discord embeds: author/header, color stripe, footer and timestamp."""
    embed = discord.Embed(
        title=f"{CUSTOM_EMOJI} {title}"[:256],
        description=description[:4096],
        color=color if color is not None else BRAND_COLOR,
        timestamp=now_utc(),
    )
    if BRAND_LOGO_URL:
        embed.set_author(name="ZTech Customer Care", icon_url=BRAND_LOGO_URL)
        embed.set_thumbnail(url=BRAND_LOGO_URL)
    else:
        embed.set_author(name="ZTech Customer Care")
    footer = footer_text or (tr(lang, footer_key) if footer_key else "ZTech Support")
    embed.set_footer(text=footer[:2048])
    return embed


def safe_text(value: str, limit: int = 3900) -> str:
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 3] + "..."


def slugify(value: str) -> str:
    """Convert a product's first word to a Discord-safe English channel slug."""
    translit = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    word = (value.strip().split() or ["product"])[0].lower()
    word = "".join(translit.get(ch, ch) for ch in word)
    word = unicodedata.normalize("NFKD", word).encode("ascii", "ignore").decode("ascii")
    word = re.sub(r"[^a-z0-9-]+", "-", word).strip("-")
    return (word[:45] or "product")


class Database:
    def __init__(self) -> None:
        data_dir = Path(os.getenv("DATA_DIR", "/app/data"))
        data_dir.mkdir(parents=True, exist_ok=True)
        self.path = Path(os.getenv("DATABASE_PATH", str(data_dir / "ztech.db")))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    def init(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS categories (
                    key TEXT PRIMARY KEY,
                    name_ru TEXT NOT NULL,
                    name_en TEXT NOT NULL,
                    is_default INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_key TEXT NOT NULL,
                    name_ru TEXT NOT NULL,
                    name_en TEXT NOT NULL,
                    description_ru TEXT NOT NULL DEFAULT '',
                    description_en TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(category_key) REFERENCES categories(key) ON DELETE CASCADE,
                    UNIQUE(category_key, name_ru),
                    UNIQUE(category_key, name_en)
                );
                CREATE TABLE IF NOT EXISTS counters (
                    name TEXT PRIMARY KEY,
                    next_value INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_no INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL UNIQUE,
                    user_id INTEGER NOT NULL,
                    lang TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    category_key TEXT NOT NULL DEFAULT '',
                    product_name TEXT NOT NULL DEFAULT '',
                    request_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    channel_base TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    closed_at TEXT NOT NULL DEFAULT '',
                    workflow_status TEXT NOT NULL DEFAULT 'in_progress'
                );
                CREATE INDEX IF NOT EXISTS idx_tickets_user_status ON tickets(user_id, status);
                CREATE TABLE IF NOT EXISTS roblox_accounts (
                    discord_user_id INTEGER PRIMARY KEY,
                    roblox_user_id TEXT NOT NULL UNIQUE,
                    username TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    profile_url TEXT NOT NULL DEFAULT '',
                    avatar_url TEXT NOT NULL DEFAULT '',
                    linked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS profile_products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discord_user_id INTEGER NOT NULL,
                    product_name TEXT NOT NULL,
                    added_by INTEGER NOT NULL,
                    added_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS storage_files (
                    product_id INTEGER PRIMARY KEY,
                    stored_path TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    uploaded_by INTEGER NOT NULL,
                    uploaded_at TEXT NOT NULL,
                    FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_profile_products_unique
                    ON profile_products(discord_user_id, product_name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_profile_products_user
                    ON profile_products(discord_user_id, id);
                """
            )
            # Backward-compatible migration: retain the customer's original request
            # so accepted applications can be shown below the welcome text in one Embed.
            ticket_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(tickets)").fetchall()
            }
            if "request_text" not in ticket_columns:
                conn.execute(
                    "ALTER TABLE tickets ADD COLUMN request_text TEXT NOT NULL DEFAULT ''"
                )
            if "workflow_status" not in ticket_columns:
                conn.execute(
                    "ALTER TABLE tickets ADD COLUMN workflow_status TEXT NOT NULL DEFAULT 'in_progress'"
                )

            # Backward-compatible migration: products created by older ZTech versions
            # receive availability=1 (available for purchase) without losing catalog data.
            product_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(products)").fetchall()
            }
            if "is_available" not in product_columns:
                conn.execute(
                    "ALTER TABLE products ADD COLUMN is_available INTEGER NOT NULL DEFAULT 1"
                )
            for key, name_ru, name_en in DEFAULT_CATEGORIES:
                conn.execute(
                    "INSERT OR IGNORE INTO categories(key, name_ru, name_en, is_default) VALUES (?, ?, ?, 1)",
                    (key, name_ru, name_en),
                )

    def roblox_account(self, discord_user_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM roblox_accounts WHERE discord_user_id=?", (discord_user_id,)
            ).fetchone()

    def save_roblox_account(self, *, discord_user_id: int, roblox_user_id: str,
                            username: str, display_name: str, profile_url: str,
                            avatar_url: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO roblox_accounts
                   (discord_user_id, roblox_user_id, username, display_name, profile_url, avatar_url, linked_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(discord_user_id) DO UPDATE SET
                     roblox_user_id=excluded.roblox_user_id, username=excluded.username,
                     display_name=excluded.display_name, profile_url=excluded.profile_url,
                     avatar_url=excluded.avatar_url, linked_at=excluded.linked_at""",
                (discord_user_id, roblox_user_id, username, display_name, profile_url,
                 avatar_url, now_utc().isoformat()),
            )

    def unlink_roblox_account(self, discord_user_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM roblox_accounts WHERE discord_user_id=?", (discord_user_id,)
            )
            return cur.rowcount > 0

    def add_profile_product(self, discord_user_id: int, product_name: str, added_by: int) -> bool:
        try:
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO profile_products(discord_user_id, product_name, added_by, added_at) VALUES (?, ?, ?, ?)",
                    (discord_user_id, product_name.strip(), added_by, now_utc().isoformat()),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def remove_profile_product(self, discord_user_id: int, product_name: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM profile_products WHERE discord_user_id=? AND product_name=? COLLATE NOCASE",
                (discord_user_id, product_name.strip()),
            )
            return cur.rowcount > 0

    def profile_products(self, discord_user_id: int) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM profile_products WHERE discord_user_id=? ORDER BY id ASC",
                (discord_user_id,),
            ).fetchall()

    def profile_product_names(self, discord_user_id: int) -> list[str]:
        return [row["product_name"] for row in self.profile_products(discord_user_id)]

    def user_owns_product(self, discord_user_id: int, product: sqlite3.Row) -> bool:
        names = {str(product["name_ru"]).casefold(), str(product["name_en"]).casefold()}
        return any(str(row["product_name"]).strip().casefold() in names
                   for row in self.profile_products(discord_user_id))

    def storage_file(self, product_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM storage_files WHERE product_id=?", (product_id,)).fetchone()

    def set_storage_file(self, product_id: int, stored_path: str, filename: str,
                         file_size: int, uploaded_by: int) -> None:
        with self.connect() as conn:
            conn.execute("""INSERT INTO storage_files(product_id, stored_path, original_filename,
                file_size, uploaded_by, uploaded_at) VALUES(?,?,?,?,?,?)
                ON CONFLICT(product_id) DO UPDATE SET stored_path=excluded.stored_path,
                original_filename=excluded.original_filename, file_size=excluded.file_size,
                uploaded_by=excluded.uploaded_by, uploaded_at=excluded.uploaded_at""",
                (product_id, stored_path, filename, file_size, uploaded_by, now_utc().isoformat()))

    def remove_storage_file(self, product_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM storage_files WHERE product_id=?", (product_id,)).fetchone()
            if row:
                conn.execute("DELETE FROM storage_files WHERE product_id=?", (product_id,))
            return row

    def next_ticket_number(self) -> int:
        """Reserve one globally unique sequence number for every ticket type.

        The prefix (question/other/service/etc.) never changes the counter.
        Reconcile the counter with existing ticket rows so an older or missing
        counter record cannot accidentally restart numbering at 0001.
        """
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT next_value FROM counters WHERE name='ticket'").fetchone()
            max_existing = conn.execute(
                "SELECT COALESCE(MAX(ticket_no), 0) AS max_no FROM tickets"
            ).fetchone()
            next_from_tickets = int(max_existing["max_no"]) + 1

            if row is None:
                number = next_from_tickets
                conn.execute(
                    "INSERT INTO counters(name, next_value) VALUES('ticket', ?)",
                    (number + 1,),
                )
            else:
                # One shared sequence for question, other, partnership and all purchases.
                number = max(int(row["next_value"]), next_from_tickets)
                conn.execute(
                    "UPDATE counters SET next_value=? WHERE name='ticket'",
                    (number + 1,),
                )
            conn.commit()
            log.info("Reserved global ticket number #%04d", number)
            return number
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def add_ticket(self, *, number: int, guild_id: int, channel_id: int, user_id: int,
                   lang: str, kind: str, category_key: str, product_name: str,
                   request_text: str = "", status: str, channel_base: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO tickets(ticket_no, guild_id, channel_id, user_id, lang, kind,
                   category_key, product_name, request_text, status, channel_base, created_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (number, guild_id, channel_id, user_id, lang, kind, category_key,
                 product_name, request_text, status, channel_base, now_utc().isoformat()),
            )

    def ticket_by_channel(self, channel_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM tickets WHERE channel_id=?", (channel_id,)).fetchone()

    def ticket_by_number(self, number: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM tickets WHERE ticket_no=?", (number,)).fetchone()

    def pending_tickets(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM tickets WHERE status='pending'").fetchall()

    def latest_ticket_for_user(self, user_id: int, statuses: tuple[str, ...] = ("open",)) -> sqlite3.Row | None:
        placeholders = ",".join("?" for _ in statuses)
        with self.connect() as conn:
            return conn.execute(
                f"SELECT * FROM tickets WHERE user_id=? AND status IN ({placeholders}) ORDER BY ticket_no DESC LIMIT 1",
                (user_id, *statuses),
            ).fetchone()

    def update_ticket_status(self, number: int, status: str) -> None:
        closed_at = now_utc().isoformat() if status in {"closed", "deleted", "declined"} else ""
        with self.connect() as conn:
            conn.execute("UPDATE tickets SET status=?, closed_at=? WHERE ticket_no=?",
                         (status, closed_at, number))

    def update_ticket_workflow_status(self, number: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE tickets SET workflow_status=? WHERE ticket_no=?", (status, number))

    def list_categories(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM categories ORDER BY is_default DESC, name_en COLLATE NOCASE").fetchall()

    def get_category(self, key: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM categories WHERE key=?", (key.lower(),)).fetchone()

    def add_category(self, key: str, name_ru: str, name_en: str) -> bool:
        try:
            with self.connect() as conn:
                conn.execute("INSERT INTO categories(key, name_ru, name_en, is_default) VALUES (?, ?, ?, 0)",
                             (key, name_ru, name_en))
            return True
        except sqlite3.IntegrityError:
            return False

    def remove_category(self, key: str) -> tuple[bool, bool]:
        with self.connect() as conn:
            row = conn.execute("SELECT is_default FROM categories WHERE key=?", (key,)).fetchone()
            if row is None:
                return False, False
            product_count = conn.execute("SELECT COUNT(*) AS n FROM products WHERE category_key=?", (key,)).fetchone()["n"]
            if row["is_default"] and product_count:
                return True, False
            conn.execute("DELETE FROM products WHERE category_key=?", (key,))
            conn.execute("DELETE FROM categories WHERE key=?", (key,))
            return True, True

    def list_products(self, category_key: str) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM products WHERE category_key=? ORDER BY name_en COLLATE NOCASE",
                                (category_key,)).fetchall()

    def add_product(self, category_key: str, name_ru: str, name_en: str,
                    description_ru: str = "", description_en: str = "") -> bool:
        try:
            with self.connect() as conn:
                conn.execute(
                    """INSERT INTO products(category_key, name_ru, name_en, description_ru, description_en)
                       VALUES (?, ?, ?, ?, ?)""",
                    (category_key, name_ru, name_en, description_ru, description_en),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def product_by_id(self, product_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()

    def set_product_availability(self, category_key: str, product_id: int, is_available: bool) -> sqlite3.Row | None:
        with self.connect() as conn:
            product = conn.execute(
                "SELECT * FROM products WHERE id=? AND category_key=?",
                (product_id, category_key),
            ).fetchone()
            if product is None:
                return None
            conn.execute(
                "UPDATE products SET is_available=? WHERE id=?",
                (1 if is_available else 0, product_id),
            )
            return conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()

    def remove_product(self, category_key: str, exact_name: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM products WHERE category_key=? AND (name_ru=? OR name_en=?)",
                (category_key, exact_name, exact_name),
            )
            return cur.rowcount > 0


class ZTechBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True
        intents.messages = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self.db = Database()
        self.flows: dict[int, DMFlow] = {}
        self._runtime_flags: set[str] = set()
        self._presence_index = 0
        self.roblox_oauth_pending: dict[str, tuple[int, str, float]] = {}
        self._oauth_runner: web.AppRunner | None = None

    async def setup_hook(self) -> None:
        local_names = sorted(command.name for command in self.tree.get_commands())
        log.info("Application commands loaded locally (%s): %s", len(local_names), ", ".join(local_names) or "none")
        # Global sync is required for application commands to be available in DMs.
        global_synced = await self.tree.sync()
        log.info("Global application commands synced (%s).", len(global_synced))
        if GUILD_ID:
            guild_obj = discord.Object(id=GUILD_ID)
            # Also copy commands to the configured server for near-instant guild updates.
            self.tree.copy_global_to(guild=guild_obj)
            synced = await self.tree.sync(guild=guild_obj)
            synced_names = sorted(command.name for command in synced)
            log.info(
                "Slash commands synced to guild %s (%s): %s",
                GUILD_ID, len(synced_names), ", ".join(synced_names) or "none",
            )
        else:
            synced_names = sorted(command.name for command in global_synced)
            log.warning("GUILD_ID is empty; global commands synced (%s): %s", len(synced_names), ", ".join(synced_names))
        # Re-register the staff approval buttons for applications still waiting after a restart.
        for row in self.db.pending_tickets():
            self.add_view(ApprovalView(int(row["ticket_no"]), int(row["user_id"]), row["lang"]))

        oauth_enabled = bool(ROBLOX_CLIENT_ID and ROBLOX_CLIENT_SECRET and ROBLOX_REDIRECT_URI)
        downloads_enabled = bool(DOWNLOAD_PUBLIC_BASE_URL and DOWNLOAD_SIGNING_SECRET)
        if oauth_enabled or downloads_enabled:
            app = web.Application(client_max_size=16 * 1024)
            app["ztech_bot"] = self
            if oauth_enabled:
                app.router.add_get("/roblox/callback", roblox_oauth_callback)
            if downloads_enabled:
                app.router.add_get("/download/{token}", download_product_file)
            self._oauth_runner = web.AppRunner(app, access_log=None)
            await self._oauth_runner.setup()
            site = web.TCPSite(self._oauth_runner, host="0.0.0.0", port=OAUTH_WEB_PORT)
            await site.start()
            log.info("ZTech HTTP endpoints listening on port %s (OAuth=%s, downloads=%s)",
                     OAUTH_WEB_PORT, oauth_enabled, downloads_enabled)
        else:
            log.warning("HTTP features disabled: configure Roblox OAuth and/or DOWNLOAD_PUBLIC_BASE_URL + DOWNLOAD_SIGNING_SECRET.")

    async def close(self) -> None:
        if self._oauth_runner is not None:
            await self._oauth_runner.cleanup()
            self._oauth_runner = None
        await super().close()

    async def on_ready(self) -> None:
        log.info("ZTech bot ready as %s (%s)", self.user, self.user.id if self.user else "unknown")
        log.info("Ticket chat mode: %s | embed color: #%06X", MESSAGE_MODE, BRAND_COLOR)
        if not self.rotate_presence.is_running():
            self.rotate_presence.start()

    @tasks.loop(seconds=PRESENCE_ROTATION_SECONDS)
    async def rotate_presence(self) -> None:
        # Discord displays the bot's configured avatar next to its name.
        # Standard bot presence does not support a custom uploaded logo per activity.
        activities = (
            discord.Activity(
                type=discord.ActivityType.watching,
                name="Смотрит как выкачать продукты Digital Technologies",
            ),
            discord.Activity(
                type=discord.ActivityType.playing,
                name="Играет в укради товар у Digital Technologies",
            ),
            discord.Activity(
                type=discord.ActivityType.competing,
                name="Соревнуется в количестве ликнутых товаров",
            ),
        )
        activity = activities[self._presence_index]
        await self.change_presence(activity=activity, status=discord.Status.online)
        log.info("Presence updated: %s | %s", activity.type.name, activity.name)
        self._presence_index = (self._presence_index + 1) % len(activities)

    @rotate_presence.before_loop
    async def before_rotate_presence(self) -> None:
        await self.wait_until_ready()

    @rotate_presence.error
    async def rotate_presence_error(self, error: BaseException) -> None:
        log.exception("Presence rotation failed", exc_info=error)

    def get_staff_role(self, guild: discord.Guild) -> discord.Role | None:
        return guild.get_role(STAFF_ROLE_ID) if STAFF_ROLE_ID else None

    def has_staff_role(self, member: discord.Member) -> bool:
        """Strict check for ticket commands: the configured STAFF_ROLE_ID is required."""
        role = self.get_staff_role(member.guild)
        return bool(role and role in member.roles)

    def is_staff(self, member: discord.Member) -> bool:
        # Broader staff check used for catalog/admin workflows and staff chat routing.
        if member.guild_permissions.manage_guild or member.guild_permissions.administrator:
            return True
        return self.has_staff_role(member)

    async def get_member(self, guild: discord.Guild, user_id: int) -> discord.Member | None:
        member = guild.get_member(user_id)
        if member:
            return member
        try:
            return await guild.fetch_member(user_id)
        except discord.HTTPException:
            return None

    async def notify_user(self, user_id: int, lang: str, embed: discord.Embed,
                          channel: discord.TextChannel | None = None, *, link_label: str | None = None) -> None:
        user = self.get_user(user_id)
        if user is None:
            try:
                user = await self.fetch_user(user_id)
            except discord.HTTPException:
                return
        view = TicketLinkView(channel.jump_url, link_label or tr(lang, "open_ticket")) if channel else None
        # Status changes and ticket-created notifications are always separate new DMs.
        # They must not overwrite the customer's language/menu wizard message.
        try:
            await user.send(embed=embed, view=view)
        except discord.Forbidden:
            log.info("Could not DM user %s (DMs disabled)", user_id)
        except discord.HTTPException:
            log.exception("Could not send ZTech notification to user %s", user_id)

    async def relay_to_user(self, ticket: sqlite3.Row, message: discord.Message) -> None:
        lang = ticket["lang"]
        user = self.get_user(int(ticket["user_id"]))
        if user is None:
            try:
                user = await self.fetch_user(int(ticket["user_id"]))
            except discord.HTTPException:
                return
        content = safe_text(message.content or "*(attachment / embed)*", 3900)
        if message.attachments:
            urls = "\n".join(f"[{a.filename}]({a.url})" for a in message.attachments)
            content = safe_text(f"{content}\n\n{tr(lang, 'attachment')}:\n{urls}", 3900)
        embed = make_embed(lang, tr(lang, "staff_new_message"), content, footer_key="staff_message_footer")
        if message.author.display_avatar:
            embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
        try:
            await user.send(embed=embed)
        except discord.Forbidden:
            log.info("Could not relay ticket message to user %s", ticket["user_id"])

    async def relay_to_ticket(self, ticket: sqlite3.Row, message: discord.Message) -> None:
        channel = self.get_channel(int(ticket["channel_id"]))
        if not isinstance(channel, discord.TextChannel):
            try:
                channel = await self.fetch_channel(int(ticket["channel_id"]))
            except discord.HTTPException:
                return
        lang = ticket["lang"]
        content = safe_text(message.content or "*(attachment / embed)*", 3900)
        if message.attachments:
            urls = "\n".join(f"[{a.filename}]({a.url})" for a in message.attachments)
            content = safe_text(f"{content}\n\n{tr(lang, 'attachment')}:\n{urls}", 3900)
        embed = make_embed(lang, tr(lang, "customer_new_message"), content, footer_key="customer_footer")
        embed.set_author(name=str(message.author), icon_url=message.author.display_avatar.url)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.exception("Could not relay DM from %s to ticket %s", message.author.id, ticket["ticket_no"])

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        # Customer DM: validate the saved ticket channel before treating the ticket as open.
        if isinstance(message.channel, discord.DMChannel):
            active = self.db.latest_ticket_for_user(message.author.id, ("open",))
            if active:
                try:
                    # Fetch from the API rather than trusting a possibly stale cache entry.
                    channel = await self.fetch_channel(int(active["channel_id"]))
                except discord.NotFound:
                    # The channel was deleted manually. Mark the database row stale so
                    # the customer can start a fresh request instead of being trapped.
                    self.db.update_ticket_status(int(active["ticket_no"]), "closed")
                    log.info("Ticket #%04d channel %s no longer exists; marked closed", active["ticket_no"], active["channel_id"])
                    active = None
                except discord.Forbidden:
                    log.warning("Cannot verify ticket channel %s (missing access); leaving ticket status unchanged", active["channel_id"])
                    try:
                        await message.author.send(
                            "Не могу проверить доступ к вашему тикету. Обратитесь к команде ZTech. / "
                            "I cannot verify access to your ticket. Please contact the ZTech team."
                        )
                    except discord.HTTPException:
                        pass
                    return
                except discord.HTTPException:
                    log.exception("Could not verify ticket channel %s", active["channel_id"])
                    return

            # No automatic reactions: an incoming DM is handled by the support flow.

            if active:
                if MESSAGE_MODE == "modmail":
                    await self.relay_to_ticket(active, message)
                else:
                    # In channel mode, do not copy DMs into the ticket. The customer
                    # and staff communicate directly in the private Discord channel.
                    reminder_key = f"ztech_channel_reminder:{message.author.id}"
                    if reminder_key not in self._runtime_flags:
                        self._runtime_flags.add(reminder_key)
                        channel = channel if isinstance(channel, discord.TextChannel) else None
                        if isinstance(channel, discord.TextChannel):
                            lang = active["lang"]
                            reminder = make_embed(
                                lang,
                                "Продолжите в канале тикета" if lang == "ru" else "Continue in your ticket",
                                ("Ваш тикет уже открыт. Чтобы сообщения не дублировались, отправляйте дальнейшие ответы непосредственно в приватном канале тикета на сервере ZTech." if lang == "ru" else "Your ticket is already open. To avoid duplicated messages, please send further replies directly in your private ticket channel on the ZTech server."),
                                footer_text="ZTech Customer Care",
                                color=ZTECH_PALETTE["lavender"],
                            )
                            try:
                                await message.author.send(
                                    embed=reminder,
                                    view=TicketLinkView(channel.jump_url, tr(lang, "open_ticket")),
                                )
                            except discord.Forbidden:
                                pass
                return
            pending = self.db.latest_ticket_for_user(message.author.id, ("pending",))
            if pending:
                try:
                    await self.fetch_channel(int(pending["channel_id"]))
                except discord.NotFound:
                    self.db.update_ticket_status(int(pending["ticket_no"]), "closed")
                    log.info("Pending ticket #%04d channel was deleted; marked closed", pending["ticket_no"])
                    pending = None
                except discord.Forbidden:
                    log.warning("Cannot verify pending ticket channel %s", pending["channel_id"])
                    pending = None
                except discord.HTTPException:
                    log.exception("Could not verify pending ticket channel %s", pending["channel_id"])
                    return
            if pending:
                lang = pending["lang"]
                embed = make_embed(lang, tr(lang, "pending_title"), tr(lang, "pending_exists"))
                flow = self.flows.get(message.author.id)
                if flow and flow.message:
                    await flow.set_panel(embed)
                else:
                    try:
                        await message.author.send(embed=embed)
                    except discord.HTTPException:
                        pass
                return
            # There is no live or pending ticket. Always restart the wizard.
            # Reuse the previous DM panel when possible so the user sees the language
            # selector again instead of getting stuck on an old completed-ticket screen.
            flow = self.flows.get(message.author.id)
            if flow is None:
                flow = DMFlow(self, message.author)
                self.flows[message.author.id] = flow
            await flow.start()
            return

        # Staff message in an open ticket: deliver it to the customer's DM.
        if isinstance(message.channel, discord.TextChannel):
            ticket = self.db.ticket_by_channel(message.channel.id)
            if ticket and ticket["status"] == "open" and MESSAGE_MODE == "modmail":
                member = message.author if isinstance(message.author, discord.Member) else None
                if member and self.is_staff(member):
                    await self.relay_to_user(ticket, message)


bot = ZTechBot()


def make_download_token(user_id: int, product_id: int, expires_at: int) -> str:
    payload = f"{user_id}.{product_id}.{expires_at}".encode("ascii")
    signature = hmac_sha256(DOWNLOAD_SIGNING_SECRET, payload)
    payload_part = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    signature_part = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return payload_part + "." + signature_part


def hmac_sha256(secret: str, payload: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()


async def download_product_file(request: web.Request) -> web.StreamResponse:
    """Serve a short-lived, signed ZIP URL after rechecking the purchaser's license."""
    if not DOWNLOAD_SIGNING_SECRET:
        raise web.HTTPServiceUnavailable(text="Downloads are not configured.")
    token = request.match_info.get("token", "")
    try:
        payload_part, signature_part = token.split(".", 1)
        payload = base64.urlsafe_b64decode(payload_part + "=" * (-len(payload_part) % 4))
        signature = base64.urlsafe_b64decode(signature_part + "=" * (-len(signature_part) % 4))
        if not hmac.compare_digest(signature, hmac_sha256(DOWNLOAD_SIGNING_SECRET, payload)):
            raise ValueError("bad signature")
        user_raw, product_raw, expires_raw = payload.decode("ascii").split(".")
        user_id, product_id, expires_at = int(user_raw), int(product_raw), int(expires_raw)
        if expires_at < int(time.time()) or expires_at > int(time.time()) + DOWNLOAD_LINK_TTL_SECONDS + 30:
            raise ValueError("expired token")
    except Exception:
        raise web.HTTPForbidden(text="This download link is invalid or expired.")

    product = bot.db.product_by_id(product_id)
    stored = bot.db.storage_file(product_id)
    if product is None or stored is None or not bot.db.user_owns_product(user_id, product):
        raise web.HTTPForbidden(text="No active license was found for this download.")
    file_path = Path(stored["stored_path"]).resolve()
    storage_root = (Path(os.getenv("DATA_DIR", "/app/data")) / "storage").resolve()
    if storage_root not in file_path.parents or not file_path.is_file():
        raise web.HTTPNotFound(text="The product file is not available.")
    safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", str(stored["original_filename"]))[:120] or "product.zip"
    return web.FileResponse(path=file_path, headers={
        "Content-Type": ("application/zip" if Path(safe_name).suffix.casefold() == ".zip"
                         else "application/vnd.rar"),
        "Content-Disposition": f'attachment; filename="{safe_name}"',
        "Cache-Control": "no-store, private",
        "X-Content-Type-Options": "nosniff",
    })


async def roblox_oauth_callback(request: web.Request) -> web.Response:
    """Complete Roblox OAuth and bind the verified Roblox identity to Discord."""
    client: ZTechBot = request.app["ztech_bot"]
    state = request.query.get("state", "")
    code = request.query.get("code", "")
    error = request.query.get("error_description") or request.query.get("error")
    pending = client.roblox_oauth_pending.pop(state, None) if state else None
    if error:
        return web.Response(text="Roblox authorization was cancelled. You can close this page and try /link again.", content_type="text/plain", status=400)
    if not code or not pending:
        return web.Response(text="This Roblox link request is missing or expired. Return to Discord and use /link again.", content_type="text/plain", status=400)

    discord_user_id, code_verifier, expires_at = pending
    if time.time() > expires_at:
        return web.Response(text="This Roblox link request expired. Return to Discord and use /link again.", content_type="text/plain", status=400)

    timeout = aiohttp.ClientTimeout(total=20)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            token_payload = {
                "grant_type": "authorization_code",
                "code": code,
                "client_id": ROBLOX_CLIENT_ID,
                "client_secret": ROBLOX_CLIENT_SECRET,
                "redirect_uri": ROBLOX_REDIRECT_URI,
                "code_verifier": code_verifier,
            }
            async with session.post(
                "https://apis.roblox.com/oauth/v1/token", data=token_payload
            ) as response:
                token_data = await response.json(content_type=None)
                if response.status >= 400 or not token_data.get("access_token"):
                    log.warning("Roblox OAuth token exchange failed: HTTP %s", response.status)
                    return web.Response(text="Roblox authorization could not be completed. Please return to Discord and try /link again.", content_type="text/plain", status=400)

            headers = {"Authorization": f"Bearer {token_data['access_token']}"}
            async with session.get(
                "https://apis.roblox.com/oauth/v1/userinfo", headers=headers
            ) as response:
                user_data = await response.json(content_type=None)
                if response.status >= 400 or not user_data.get("sub"):
                    log.warning("Roblox userinfo request failed: HTTP %s", response.status)
                    return web.Response(text="Roblox did not return a profile. Please try /link again.", content_type="text/plain", status=400)

        roblox_user_id = str(user_data["sub"])
        username = str(user_data.get("preferred_username") or user_data.get("nickname") or user_data.get("name") or roblox_user_id)[:100]
        display_name = str(user_data.get("name") or user_data.get("nickname") or username)[:100]
        profile_url = str(user_data.get("profile") or f"https://www.roblox.com/users/{roblox_user_id}/profile")[:500]
        avatar_url = str(user_data.get("picture") or "")[:1000]
        client.db.save_roblox_account(
            discord_user_id=discord_user_id, roblox_user_id=roblox_user_id,
            username=username, display_name=display_name,
            profile_url=profile_url, avatar_url=avatar_url,
        )
    except sqlite3.IntegrityError:
        return web.Response(text="This Roblox account is already linked to another Discord account. If this is an error, contact ZTech staff.", content_type="text/plain", status=409)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
        log.exception("Roblox OAuth callback failed")
        return web.Response(text="A temporary error occurred while connecting Roblox. Please return to Discord and try again.", content_type="text/plain", status=502)

    try:
        user = client.get_user(discord_user_id) or await client.fetch_user(discord_user_id)
        embed = make_embed(
            "en", "Roblox account connected",
            f"Your Roblox account **{discord.utils.escape_markdown(username)}** has been successfully linked to your Discord profile.",
            color=ZTECH_PALETTE["blue"],
        )
        await user.send(embed=embed)
    except (discord.HTTPException, discord.NotFound):
        pass
    return web.Response(
        text="Roblox account connected successfully. You can return to Discord and use /profile.",
        content_type="text/plain",
    )


class OAuthLinkView(discord.ui.View):
    def __init__(self, url: str) -> None:
        super().__init__(timeout=300)
        self.add_item(discord.ui.Button(label="Connect Roblox Account", style=discord.ButtonStyle.link, url=url))


def build_profile_embed(member: discord.Member | discord.User, roblox: sqlite3.Row | None,
                        products: list[sqlite3.Row], page: int) -> discord.Embed:
    page_size = 8
    page_count = max(1, (len(products) + page_size - 1) // page_size)
    page = max(0, min(page, page_count - 1))
    embed = discord.Embed(
        title=f"Profile of {member.display_name}"[:256],
        color=BRAND_COLOR, timestamp=now_utc(),
    )
    if BRAND_LOGO_URL:
        embed.set_author(name="ZTech Customer Profile", icon_url=BRAND_LOGO_URL)
    else:
        embed.set_author(name="ZTech Customer Profile")
    embed.add_field(name="Roblox", value=(
        f"[{discord.utils.escape_markdown(roblox['username'])}]({roblox['profile_url']})"
        if roblox else "Not connected · use `/link`"
    ), inline=True)
    embed.add_field(name="Discord", value=discord.utils.escape_markdown(member.display_name), inline=True)
    embed.add_field(name="Roblox ID", value=f"`{roblox['roblox_user_id']}`" if roblox else "—", inline=True)
    embed.add_field(name="Discord ID", value=f"`{member.id}`", inline=True)

    if roblox and roblox["avatar_url"]:
        embed.set_thumbnail(url=roblox["avatar_url"])
    elif member.display_avatar:
        embed.set_thumbnail(url=member.display_avatar.url)

    selected = products[page * page_size:(page + 1) * page_size]
    if selected:
        lines = [discord.utils.escape_markdown(row["product_name"]) for row in selected]
        product_text = "\n".join(lines)
    else:
        product_text = "No purchased products have been added yet."
    embed.add_field(name="Purchased Products", value=product_text[:1024], inline=False)
    embed.add_field(name="Page", value=f"{page + 1} / {page_count}", inline=False)
    embed.set_footer(text="ZTech Customer Profile")
    return embed


class ProfileView(discord.ui.View):
    def __init__(self, member: discord.Member | discord.User, page: int = 0) -> None:
        super().__init__(timeout=300)
        self.member = member
        self.page = page
        self.page_count = max(1, (len(bot.db.profile_products(member.id)) + 7) // 8)
        self.previous_button.disabled = page <= 0
        self.next_button.disabled = page >= self.page_count - 1

    async def update(self, interaction: discord.Interaction, delta: int) -> None:
        self.page = max(0, min(self.page + delta, self.page_count - 1))
        products = bot.db.profile_products(self.member.id)
        roblox = bot.db.roblox_account(self.member.id)
        self.previous_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= self.page_count - 1
        await interaction.response.edit_message(
            embed=build_profile_embed(self.member, roblox, products, self.page), view=self
        )

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, emoji="◀")
    async def previous_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.update(interaction, -1)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, emoji="▶")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.update(interaction, 1)


class TicketLinkView(discord.ui.View):
    def __init__(self, url: str, label: str) -> None:
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label=label[:80], style=discord.ButtonStyle.link, url=url))


class DMFlow:
    def __init__(self, client: ZTechBot, user: discord.User | discord.Member) -> None:
        self.bot = client
        self.user = user
        self.lang = "en"
        self.message: discord.Message | None = None
        self.selected_category = ""
        self.last_activity = time.monotonic()

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    async def start(self) -> None:
        # Starting the flow always resets the wizard to language selection. If the
        # previous panel still exists, edit it instead of sending another message.
        self.lang = "en"
        self.selected_category = ""
        self.touch()
        embed = make_embed(
            "en", "Welcome to ZTech Customer Care",
            "**Добро пожаловать!**\nВыберите язык общения, чтобы открыть меню поддержки и магазина.\n\n**Welcome!**\nSelect your preferred language to open the support and shop menu.\n\nПосле выбора языка вы сможете задать вопрос о товаре, оформить покупку, отправить предложение о партнёрстве или обратиться по другому вопросу.\n\nAfter selecting a language, you can ask about a product, start a purchase request, submit a partnership proposal or contact us about anything else.",
            footer_text="ZTech Customer Care · Support & Shop",
            color=ZTECH_PALETTE["blue"],
        )
        if self.message is not None:
            try:
                await self.message.edit(embed=embed, view=LanguageView(self))
                return
            except discord.NotFound:
                self.message = None
            except discord.Forbidden:
                self.message = None
            except discord.HTTPException:
                log.exception("Could not reset the existing language panel for user %s", self.user.id)
                self.message = None
        try:
            dm = self.user.dm_channel or await self.user.create_dm()
            self.message = await dm.send(embed=embed, view=LanguageView(self))
        except discord.Forbidden:
            log.info("User %s has DMs disabled", self.user.id)

    async def edit_from_interaction(self, interaction: discord.Interaction,
                                    embed: discord.Embed, view: discord.ui.View | None) -> None:
        self.touch()
        if interaction.response.is_done():
            if self.message:
                await self.message.edit(embed=embed, view=view)
        else:
            await interaction.response.edit_message(embed=embed, view=view)
            if interaction.message:
                self.message = interaction.message

    async def show_main(self, interaction: discord.Interaction) -> None:
        embed = make_embed(
            self.lang, tr(self.lang, "choose_type_title"), tr(self.lang, "choose_type"),
            color=ZTECH_PALETTE["violet"],
        )
        await self.edit_from_interaction(interaction, embed, MainCategoryView(self))

    async def show_product_categories(self, interaction: discord.Interaction) -> None:
        cats = bot.db.list_categories()[:25]
        if not cats:
            embed = make_embed(self.lang, tr(self.lang, "choose_category_title"), tr(self.lang, "no_products"))
            await self.edit_from_interaction(interaction, embed, BackToMainView(self))
            return
        embed = make_embed(
            self.lang, tr(self.lang, "choose_category_title"), tr(self.lang, "choose_category"),
            color=ZTECH_PALETTE["orange"],
        )
        await self.edit_from_interaction(interaction, embed, CategoryMenuView(self, cats))

    async def show_products(self, interaction: discord.Interaction, category_key: str, page: int = 0) -> None:
        category = bot.db.get_category(category_key)
        if not category:
            embed = make_embed(self.lang, tr(self.lang, "choose_category_title"), tr(self.lang, "category_missing"))
            await self.edit_from_interaction(interaction, embed, BackToCategoriesView(self))
            return
        products = bot.db.list_products(category_key)
        if not products:
            embed = make_embed(self.lang, tr(self.lang, "choose_product_title"), tr(self.lang, "no_products"))
            await self.edit_from_interaction(interaction, embed, BackToCategoriesView(self))
            return
        total_pages = max(1, (len(products) + 24) // 25)
        page = max(0, min(page, total_pages - 1))
        name = category["name_en"] if self.lang == "en" else category["name_ru"]
        embed = make_embed(
            self.lang,
            tr(self.lang, "choose_product_title"),
            f"**{name}**\n{tr(self.lang, 'choose_product')}\n\n*{page + 1}/{total_pages}*",
            color=ZTECH_PALETTE["pink"],
        )
        await self.edit_from_interaction(interaction, embed, ProductMenuView(self, category_key, products, page, total_pages))

    async def show_products_after_unavailable(self, category_key: str) -> None:
        category = bot.db.get_category(category_key)
        products = bot.db.list_products(category_key)
        if not category or not products:
            return
        total_pages = max(1, (len(products) + 24) // 25)
        category_name = category["name_en"] if self.lang == "en" else category["name_ru"]
        panel = make_embed(
            self.lang,
            tr(self.lang, "choose_product_title"),
            f"**{category_name}**\n{tr(self.lang, 'choose_product')}\n\n*1/{total_pages}*",
            color=ZTECH_PALETTE["pink"],
        )
        await self.set_panel(panel, ProductMenuView(self, category_key, products, 0, total_pages))

    async def set_panel(self, embed: discord.Embed, view: discord.ui.View | None = None) -> None:
        self.touch()
        if self.message:
            try:
                await self.message.edit(embed=embed, view=view)
            except discord.HTTPException:
                pass

    async def retire_panel(self) -> None:
        """Disable the completed wizard controls without replacing its content."""
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    async def finish_request(self, *, kind: str, description: str, product: dict[str, Any] | None = None) -> None:
        guild = bot.get_guild(GUILD_ID) if GUILD_ID else None
        if guild is None:
            await self.set_panel(make_embed(self.lang, "ZTech", "Guild configuration is missing."))
            return
        member = await bot.get_member(guild, self.user.id)
        if member is None:
            await self.set_panel(make_embed(self.lang, "ZTech", tr(self.lang, "server_required")))
            return

        active = bot.db.latest_ticket_for_user(self.user.id, ("open",))
        if active:
            channel = guild.get_channel(int(active["channel_id"]))
            embed = make_embed(self.lang, tr(self.lang, "created_title"), tr(self.lang, "already_open"))
            await self.retire_panel()
            await bot.notify_user(self.user.id, self.lang, embed, channel if isinstance(channel, discord.TextChannel) else None)
            bot.flows.pop(self.user.id, None)
            return
        pending = bot.db.latest_ticket_for_user(self.user.id, ("pending",))
        if pending:
            await self.retire_panel()
            await bot.notify_user(self.user.id, self.lang, make_embed(self.lang, tr(self.lang, "pending_title"), tr(self.lang, "pending_exists")))
            bot.flows.pop(self.user.id, None)
            return

        if product is not None:
            current_product = bot.db.product_by_id(int(product["id"]))
            if current_product is None or not bool(current_product["is_available"]):
                product_label = product["name_en"] if self.lang == "en" else product["name_ru"]
                await bot.notify_user(
                    self.user.id,
                    self.lang,
                    make_embed(
                        self.lang,
                        tr(self.lang, "product_unavailable_title"),
                        tr(self.lang, "product_unavailable_text", product=product_label),
                        color=ZTECH_PALETTE["orange"],
                    ),
                )
                await self.show_products_after_unavailable(product["category_key"])
                return
            product = dict(current_product)

        category_key = product["category_key"] if product else ""
        product_name = (product["name_en"] if self.lang == "en" else product["name_ru"]) if product else ""
        number = bot.db.next_ticket_number()
        approval_required = kind in {"partnership", "other"}
        # Channel names must stay English even when the customer selected Russian.
        channel_product_name = product["name_en"] if product else product_name
        base = self.channel_base(kind, category_key, channel_product_name)
        lang_flag = "🇷🇺" if self.lang == "ru" else "🇬🇧"
        channel_name = f"{lang_flag}-{base}-{number:04d}"

        parent = guild.get_channel(TICKETS_CATEGORY_ID) if TICKETS_CATEGORY_ID else None
        staff_role = guild.get_role(STAFF_ROLE_ID) if STAFF_ROLE_ID else None
        if not isinstance(parent, discord.CategoryChannel) or staff_role is None:
            await self.set_panel(make_embed(self.lang, "ZTech setup", "Set valid TICKETS_CATEGORY_ID and STAFF_ROLE_ID environment variables."))
            return

        overwrites: dict[Any, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            staff_role: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        }
        bot_member = guild.me
        if bot_member is not None:
            overwrites[bot_member] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                manage_channels=True, manage_messages=True, attach_files=True, embed_links=True,
            )
        if not approval_required:
            overwrites[member] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, attach_files=True, embed_links=True
            )

        topic = f"ZTech ticket #{number:04d} | user={self.user.id} | kind={kind}"
        try:
            channel = await guild.create_text_channel(
                name=channel_name,
                category=parent,
                overwrites=overwrites,
                topic=topic[:1024],
                reason=f"ZTech ticket #{number:04d}",
            )
        except discord.HTTPException:
            # Some guild configurations may reject emoji channel names. Try once without the flag.
            try:
                channel = await guild.create_text_channel(
                    name=f"{base}-{number:04d}", category=parent, overwrites=overwrites,
                    topic=topic[:1024], reason=f"ZTech ticket #{number:04d}",
                )
            except discord.HTTPException:
                log.exception("Could not create ticket channel %s", channel_name)
                await self.set_panel(make_embed(
                    self.lang, "ZTech Support",
                    "Не удалось создать тикет. Сообщите администрации ZTech. / We could not create the ticket. Please contact ZTech staff.",
                ))
                return

        status = "pending" if approval_required else "open"
        bot.db.add_ticket(
            number=number, guild_id=guild.id, channel_id=channel.id, user_id=self.user.id,
            lang=self.lang, kind=kind, category_key=category_key,
            product_name=product_name, request_text=description, status=status, channel_base=base,
        )

        if approval_required:
            title = tr(self.lang, "application_review")
            fields = (
                f"**{tr(self.lang, 'from_user')}:** {self.user} (`{self.user.id}`)\n"
                f"**{tr(self.lang, 'category')}:** {tr(self.lang, kind)}\n\n"
                f"**{tr(self.lang, 'ticket_application')}:**\n{safe_text(description, 3000)}"
            )
            embed = make_embed(self.lang, title, fields, footer_key="staff_footer")
            await channel.send(embed=embed, view=ApprovalView(number, self.user.id, self.lang))
            pending_embed = make_embed(self.lang, tr(self.lang, "pending_title"), tr(self.lang, "pending_text"))
            await self.retire_panel()
            await bot.notify_user(self.user.id, self.lang, pending_embed)
            bot.flows.pop(self.user.id, None)
            return

        detail_lines = []
        if product_name:
            detail_lines.append(f"**{tr(self.lang, 'ticket_product')}:** {safe_text(product_name, 300)}")
        if kind == "question":
            detail_lines.append(f"**{tr(self.lang, 'ticket_question')}:**\n{safe_text(description, 2500)}")
        elif description:
            detail_lines.append(f"**{tr(self.lang, 'ticket_request')}:**\n{safe_text(description, 2500)}")

        # Put the complete welcome/instructions and the customer's question in ONE Embed.
        # The Discord message content contains only the customer ping.
        intro = tr(self.lang, "ticket_wait").strip()
        details = "\n\n".join(detail_lines).strip()
        body = f"{intro}\n\n{details}" if details else intro
        embed = make_embed(
            self.lang, tr(self.lang, "ticket_title"), safe_text(body, 4096),
            footer_key="staff_footer",
        )
        await channel.send(
            content=member.mention,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
        )
        created_text = tr(self.lang, "created_text", number=f"{number:04d}")
        if MESSAGE_MODE == "modmail":
            created_text = (
                f"Ваше обращение **#{number:04d}** создано. Откройте тикет по кнопке ниже. "
                "После этого продолжайте переписку с командой ZTech в личных сообщениях боту — "
                "сообщения будут доставляться в тикет автоматически."
                if self.lang == "ru" else
                f"Your request **#{number:04d}** has been created. Open the ticket using the button below. "
                "After that, continue messaging the ZTech team in the bot's DMs — "
                "your messages will be relayed to the ticket automatically."
            )
        dm_embed = make_embed(self.lang, tr(self.lang, "created_title"), created_text)
        await self.retire_panel()
        await bot.notify_user(self.user.id, self.lang, dm_embed, channel)
        # The wizard is complete. A later DM after /close or manual channel deletion
        # must start a fresh language-selection flow.
        bot.flows.pop(self.user.id, None)

    @staticmethod
    def channel_base(kind: str, category_key: str, product_name: str) -> str:
        """Return the requested English ticket prefix, based on the actual request type."""
        if kind == "partnership":
            return "partnership"
        if kind == "question":
            return "question"
        if kind == "other":
            return "other"
        if kind == "purchase":
            if category_key == "services":
                return "service"
            if category_key == "assets":
                return "assets"
            if category_key in {"airports", "destinations"}:
                # Airport/destination tickets use the first word of the English product name.
                return slugify(product_name)
            # Custom catalog categories keep their own distinct English key.
            return slugify(category_key or "purchase")
        return slugify(kind or category_key or "other")


class LanguageView(discord.ui.View):
    def __init__(self, flow: DMFlow) -> None:
        super().__init__(timeout=900)
        self.flow = flow

    @discord.ui.button(label="Русский 🇷🇺", style=discord.ButtonStyle.primary, custom_id="ztech:lang:ru")
    async def russian(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.flow.lang = "ru"
        await self.flow.show_main(interaction)

    @discord.ui.button(label="English 🇬🇧", style=discord.ButtonStyle.secondary, custom_id="ztech:lang:en")
    async def english(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.flow.lang = "en"
        await self.flow.show_main(interaction)


class ActionButton(discord.ui.Button):
    """A button whose label is localized when its view is created."""
    def __init__(self, *, label: str, style: discord.ButtonStyle,
                 action: Callable[[discord.Interaction], Awaitable[None]],
                 row: int | None = None, custom_id: str | None = None) -> None:
        super().__init__(label=label[:80], style=style, row=row, custom_id=custom_id)
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.action(interaction)


class MainCategorySelect(discord.ui.Select):
    """The primary request type is selected from one dropdown, not four buttons."""

    def __init__(self, flow: DMFlow) -> None:
        self.flow = flow
        options = [
            discord.SelectOption(
                label=tr(flow.lang, "question"),
                value="question",
                description=("Уточнить характеристики, наличие или совместимость" if flow.lang == "ru" else "Ask about specifications, availability or compatibility"),
                emoji="❓",
            ),
            discord.SelectOption(
                label=tr(flow.lang, "purchase"),
                value="purchase",
                description=("Открыть каталог и выбрать нужный товар" if flow.lang == "ru" else "Browse the catalog and choose an item"),
                emoji="🛒",
            ),
            discord.SelectOption(
                label=tr(flow.lang, "partnership"),
                value="partnership",
                description=("Отправить предложение о сотрудничестве" if flow.lang == "ru" else "Submit a cooperation proposal"),
                emoji="🤝",
            ),
            discord.SelectOption(
                label=tr(flow.lang, "other"),
                value="other",
                description=("Задать вопрос по любой другой теме" if flow.lang == "ru" else "Ask about anything else"),
                emoji="💬",
            ),
        ]
        super().__init__(
            placeholder=("Выберите тип обращения..." if flow.lang == "ru" else "Select a request type..."),
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.flow.touch()
        selected = self.values[0]
        if selected == "question":
            await interaction.response.send_modal(RequestModal(self.flow, "question"))
        elif selected == "purchase":
            await self.flow.show_product_categories(interaction)
        elif selected == "partnership":
            text = PARTNERSHIP_REQUIREMENTS[self.flow.lang]
            embed = make_embed(
                self.flow.lang,
                tr(self.flow.lang, "partnership"),
                text + ("\n\n**Следующий шаг:** нажмите кнопку ниже и заполните заявку настолько подробно, насколько возможно. Это поможет команде быстрее оценить предложение." if self.flow.lang == "ru" else "\n\n**Next step:** press the button below and complete the application with as much detail as possible. This helps the team review your proposal more efficiently."),
                color=ZTECH_PALETTE["pink"],
            )
            await self.flow.edit_from_interaction(interaction, embed, PartnershipInfoView(self.flow))
        elif selected == "other":
            await interaction.response.send_modal(RequestModal(self.flow, "other"))


class MainCategoryView(discord.ui.View):
    def __init__(self, flow: DMFlow) -> None:
        super().__init__(timeout=900)
        self.add_item(MainCategorySelect(flow))


class PartnershipInfoView(discord.ui.View):
    def __init__(self, flow: DMFlow) -> None:
        super().__init__(timeout=900)
        self.flow = flow
        self.add_item(ActionButton(label=tr(flow.lang, "apply"), style=discord.ButtonStyle.primary,
                                   action=self.apply, row=0))
        self.add_item(ActionButton(label=tr(flow.lang, "back"), style=discord.ButtonStyle.secondary,
                                   action=self.back, row=0))

    async def apply(self, interaction: discord.Interaction) -> None:
        self.flow.touch()
        await interaction.response.send_modal(RequestModal(self.flow, "partnership"))

    async def back(self, interaction: discord.Interaction) -> None:
        await self.flow.show_main(interaction)


class CategorySelect(discord.ui.Select):
    def __init__(self, flow: DMFlow, categories: list[sqlite3.Row]) -> None:
        options = [
            discord.SelectOption(
                label=(row["name_en"] if flow.lang == "en" else row["name_ru"])[:100],
                value=row["key"],
            )
            for row in categories
        ]
        super().__init__(placeholder=tr(flow.lang, "choose_category")[:150], min_values=1, max_values=1, options=options)
        self.flow = flow

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.flow.show_products(interaction, self.values[0], 0)


class CategoryMenuView(discord.ui.View):
    def __init__(self, flow: DMFlow, categories: list[sqlite3.Row]) -> None:
        super().__init__(timeout=900)
        self.add_item(CategorySelect(flow, categories))
        self.add_item(BackToMainButton(flow))


class BackToMainButton(discord.ui.Button):
    def __init__(self, flow: DMFlow) -> None:
        super().__init__(label=tr(flow.lang, "back"), style=discord.ButtonStyle.secondary, row=1)
        self.flow = flow

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.flow.show_main(interaction)


class BackToMainView(discord.ui.View):
    def __init__(self, flow: DMFlow) -> None:
        super().__init__(timeout=900)
        self.add_item(BackToMainButton(flow))


class BackToCategoriesView(discord.ui.View):
    def __init__(self, flow: DMFlow) -> None:
        super().__init__(timeout=900)
        self.flow = flow
        self.add_item(BackToCategoriesButton(flow))


class BackToCategoriesButton(discord.ui.Button):
    def __init__(self, flow: DMFlow) -> None:
        super().__init__(label=tr(flow.lang, "back"), style=discord.ButtonStyle.secondary)
        self.flow = flow

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.flow.show_product_categories(interaction)


class ProductSelect(discord.ui.Select):
    def __init__(self, flow: DMFlow, products: list[sqlite3.Row]) -> None:
        self.flow = flow
        self.products = {str(row["id"]): dict(row) for row in products}
        options = []
        for row in products:
            name = row["name_en"] if flow.lang == "en" else row["name_ru"]
            desc = row["description_en"] if flow.lang == "en" else row["description_ru"]
            available = bool(row["is_available"])
            if not available:
                desc = tr(flow.lang, "product_unavailable_option")
            options.append(discord.SelectOption(
                label=name[:100],
                value=str(row["id"]),
                description=(desc[:100] if desc else None),
                emoji=("🟢" if available else "⛔"),
            ))
        super().__init__(placeholder=tr(flow.lang, "choose_product")[:150], min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        product = self.products[self.values[0]]
        if not bool(product["is_available"]):
            name = product["name_en"] if self.flow.lang == "en" else product["name_ru"]
            unavailable = make_embed(
                self.flow.lang,
                tr(self.flow.lang, "product_unavailable_title"),
                tr(self.flow.lang, "product_unavailable_text", product=name),
                color=ZTECH_PALETTE["orange"],
            )
            # Send a fresh DM response and keep the catalog menu intact.
            await interaction.response.send_message(embed=unavailable)
            return
        # Re-check the persistent state in case staff disabled the product after
        # the dropdown was rendered but before the customer selected it.
        current = bot.db.product_by_id(int(product["id"]))
        if current is None or not bool(current["is_available"]):
            name = product["name_en"] if self.flow.lang == "en" else product["name_ru"]
            unavailable = make_embed(
                self.flow.lang,
                tr(self.flow.lang, "product_unavailable_title"),
                tr(self.flow.lang, "product_unavailable_text", product=name),
                color=ZTECH_PALETTE["orange"],
            )
            await interaction.response.send_message(embed=unavailable)
            return
        product = dict(current)
        if product["category_key"] == "services":
            self.flow.touch()
            await interaction.response.send_modal(RequestModal(self.flow, "service", product=product))
        else:
            await interaction.response.defer()
            await self.flow.finish_request(kind="purchase", description="", product=product)


class ProductMenuView(discord.ui.View):
    def __init__(self, flow: DMFlow, category_key: str, products: list[sqlite3.Row], page: int, total_pages: int) -> None:
        super().__init__(timeout=900)
        start = page * 25
        self.add_item(ProductSelect(flow, products[start:start + 25]))
        self.add_item(BackToCategoriesButton(flow))
        if page > 0:
            self.add_item(ProductPageButton(flow, category_key, page - 1, tr(flow.lang, "prev"), discord.ButtonStyle.secondary))
        if page + 1 < total_pages:
            self.add_item(ProductPageButton(flow, category_key, page + 1, tr(flow.lang, "next"), discord.ButtonStyle.secondary))


class ProductPageButton(discord.ui.Button):
    def __init__(self, flow: DMFlow, category_key: str, page: int, label: str, style: discord.ButtonStyle) -> None:
        super().__init__(label=label, style=style, row=2)
        self.flow = flow
        self.category_key = category_key
        self.page = page

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.flow.show_products(interaction, self.category_key, self.page)


class RequestModal(discord.ui.Modal):
    def __init__(self, flow: DMFlow, kind: str, product: dict[str, Any] | None = None) -> None:
        self.flow = flow
        self.kind = kind
        self.product = product
        title_key = {
            "question": "question_modal_title",
            "other": "other_modal_title",
            "partnership": "partner_modal_title",
            "service": "service_modal_title",
        }[kind]
        label_key = {
            "question": "question_modal_label",
            "other": "other_modal_label",
            "partnership": "partner_modal_label",
            "service": "service_modal_label",
        }[kind]
        super().__init__(title=tr(flow.lang, title_key)[:45], timeout=600)
        self.details = discord.ui.TextInput(
            label=tr(flow.lang, label_key)[:45],
            placeholder=tr(flow.lang, "submit_placeholder")[:100],
            style=discord.TextStyle.paragraph,
            min_length=3,
            max_length=4000,
            required=True,
        )
        self.add_item(self.details)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await self.flow.finish_request(kind=self.kind, description=str(self.details.value), product=self.product)


class ApprovalView(discord.ui.View):
    def __init__(self, ticket_no: int, user_id: int, lang: str) -> None:
        super().__init__(timeout=None)
        self.ticket_no = ticket_no
        self.user_id = user_id
        self.lang = lang
        self.add_item(ActionButton(
            label=tr(lang, "approve"), style=discord.ButtonStyle.success,
            action=self.accept, custom_id=f"ztech:application:accept:{ticket_no}", row=0,
        ))
        self.add_item(ActionButton(
            label=tr(lang, "reject"), style=discord.ButtonStyle.danger,
            action=self.reject, custom_id=f"ztech:application:reject:{ticket_no}", row=0,
        ))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not bot.is_staff(interaction.user):
            await interaction.response.send_message(tr(self.lang, "staff_only"), ephemeral=True)
            return False
        return True

    async def accept(self, interaction: discord.Interaction) -> None:
        row = bot.db.ticket_by_number(self.ticket_no)
        if not row or row["status"] != "pending":
            await interaction.response.send_message("This application is no longer pending.", ephemeral=True)
            return
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Guild not found.", ephemeral=True)
            return
        member = await bot.get_member(guild, self.user_id)
        if member is None:
            await interaction.response.send_message("The applicant is no longer a member of this server.", ephemeral=True)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Ticket channel not found.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        overwrites = channel.overwrites
        overwrites[member] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, attach_files=True, embed_links=True
        )
        await channel.edit(overwrites=overwrites, reason=f"Application #{self.ticket_no:04d} accepted")
        bot.db.update_ticket_status(self.ticket_no, "open")
        # Rebuild the customer-facing ticket introduction in a single Embed.
        # First use the request saved in SQLite. For pending tickets created by an
        # older version, recover it from the review Embed before purging that message.
        application_text_raw = str(row["request_text"] or "")
        if not application_text_raw:
            marker = f"**{tr(self.lang, 'ticket_application')}:**\n"
            try:
                async for old_message in channel.history(limit=50, oldest_first=True):
                    for old_embed in old_message.embeds:
                        old_description = old_embed.description or ""
                        if marker in old_description:
                            application_text_raw = old_description.split(marker, 1)[1].strip()
                            break
                    if application_text_raw:
                        break
            except discord.HTTPException:
                log.exception("Could not recover legacy application text for ticket %s", self.ticket_no)
        try:
            await channel.purge(limit=None)
        except discord.HTTPException:
            log.exception("Could not clear approval ticket %s; check Manage Messages permission", self.ticket_no)
        wait_parts = [tr(self.lang, "ticket_wait").strip()]
        application_text = safe_text(application_text_raw, 2500)
        if application_text:
            wait_parts.append(
                f"**{tr(self.lang, 'ticket_application')}:**\n{application_text}"
            )
        wait_embed = make_embed(
            self.lang, tr(self.lang, "ticket_title"),
            safe_text("\n\n".join(wait_parts), 4096), footer_key="staff_footer",
        )
        await channel.send(
            content=member.mention,
            embed=wait_embed,
            allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
        )
        accepted = make_embed(self.lang, tr(self.lang, "accepted_title"), tr(self.lang, "accepted_text"))
        await bot.notify_user(self.user_id, self.lang, accepted, channel)
        bot.flows.pop(self.user_id, None)
        await interaction.followup.send(tr(self.lang, "approved_staff"), ephemeral=True)

    async def reject(self, interaction: discord.Interaction) -> None:
        row = bot.db.ticket_by_number(self.ticket_no)
        if not row or row["status"] != "pending":
            await interaction.response.send_message("This application is no longer pending.", ephemeral=True)
            return
        channel = interaction.channel
        bot.db.update_ticket_status(self.ticket_no, "declined")
        if isinstance(channel, discord.TextChannel):
            try:
                await channel.edit(name=f"declined-{self.ticket_no:04d}")
            except discord.HTTPException:
                pass
        declined = make_embed(self.lang, tr(self.lang, "rejected_title"), tr(self.lang, "rejected_text"))
        await bot.notify_user(self.user_id, self.lang, declined)
        bot.flows.pop(self.user_id, None)
        if interaction.message:
            try:
                await interaction.message.edit(view=None)
            except discord.HTTPException:
                pass
        await interaction.response.send_message(tr(self.lang, "rejected_staff"), ephemeral=True)


async def staff_and_ticket(interaction: discord.Interaction) -> sqlite3.Row | None:
    # Ticket-management commands require the exact configured STAFF_ROLE_ID.
    # Administrator/Manage Server permissions alone do not bypass this rule.
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return None
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message(tr("en", "ticket_not_found"), ephemeral=True)
        return None
    row = bot.db.ticket_by_channel(interaction.channel.id)
    if row is None:
        await interaction.response.send_message(tr("en", "ticket_not_found"), ephemeral=True)
        return None
    return row


async def check_catalog_admin(interaction: discord.Interaction) -> bool:
    if not isinstance(interaction.user, discord.Member) or not bot.is_staff(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return False
    if PRODUCTS_ADMIN_CHANNEL_ID and interaction.channel_id != PRODUCTS_ADMIN_CHANNEL_ID:
        await interaction.response.send_message(tr("en", "admin_channel_only"), ephemeral=True)
        return False
    if not PRODUCTS_ADMIN_CHANNEL_ID:
        await interaction.response.send_message("Set PRODUCTS_ADMIN_CHANNEL_ID first.", ephemeral=True)
        return False
    return True


@bot.tree.command(name="profile", description="View your ZTech profile or another member's profile")
@app_commands.describe(member="The server member whose profile you want to view")
async def profile_command(interaction: discord.Interaction, member: discord.Member | None = None) -> None:
    target = member or interaction.user
    products = bot.db.profile_products(target.id)
    roblox = bot.db.roblox_account(target.id)
    view = ProfileView(target)
    await interaction.response.send_message(
        embed=build_profile_embed(target, roblox, products, 0), view=view
    )


@bot.tree.command(name="link", description="Connect your Roblox account to your ZTech profile")
async def link_roblox(interaction: discord.Interaction) -> None:
    if not (ROBLOX_CLIENT_ID and ROBLOX_CLIENT_SECRET and ROBLOX_REDIRECT_URI):
        await interaction.response.send_message(
            "Roblox linking is not configured yet. ZTech staff must configure ROBLOX_CLIENT_ID, "
            "ROBLOX_CLIENT_SECRET and ROBLOX_REDIRECT_URI in the host environment.", ephemeral=True
        )
        return
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    bot.roblox_oauth_pending[state] = (interaction.user.id, verifier, time.time() + 600)
    # Expired states are discarded whenever a new authorization is requested.
    bot.roblox_oauth_pending = {key: value for key, value in bot.roblox_oauth_pending.items() if value[2] > time.time()}
    params = {
        "client_id": ROBLOX_CLIENT_ID,
        "redirect_uri": ROBLOX_REDIRECT_URI,
        "scope": "openid profile",
        "response_type": "code",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = "https://apis.roblox.com/oauth/v1/authorize?" + urlencode(params)
    embed = make_embed(
        "en", "Connect your Roblox account",
        "Press the button below to authorize ZTech through Roblox. Your Roblox password is never shared with ZTech. "
        "This authorization link expires in 10 minutes.",
    )
    await interaction.response.send_message(embed=embed, view=OAuthLinkView(url), ephemeral=True)


@bot.tree.command(name="unlink", description="Disconnect your Roblox account from your ZTech profile")
async def unlink_roblox(interaction: discord.Interaction) -> None:
    removed = bot.db.unlink_roblox_account(interaction.user.id)
    message = (
        "Your Roblox account has been disconnected from your ZTech profile."
        if removed else "Your Discord profile does not currently have a linked Roblox account."
    )
    await interaction.response.send_message(message, ephemeral=True)


@bot.tree.command(name="license_give", description="Give a product license to a member (Moderators)")
@app_commands.describe(member="Member receiving the license", product_id="Product from the catalog")
async def license_give(interaction: discord.Interaction, member: discord.Member, product_id: int) -> None:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return
    product = bot.db.product_by_id(product_id)
    if product is None:
        await interaction.response.send_message("Product ID not found. Choose a product from the catalog.", ephemeral=True)
        return
    # Store the canonical English catalog name. /retrieve matches both RU and EN names.
    product_name = str(product["name_en"]).strip()
    added = bot.db.add_profile_product(member.id, product_name, interaction.user.id)
    if added:
        await interaction.response.send_message(
            f"License **{discord.utils.escape_markdown(product_name)}** (ID {product_id}) granted to {member.mention}.",
            ephemeral=True,
        )
    else:
        await interaction.response.send_message(
            f"{member.mention} already has a license for **{discord.utils.escape_markdown(product_name)}**.",
            ephemeral=True,
        )


@license_give.autocomplete("product_id")
async def license_give_product_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        return []
    needle = current.casefold()
    matches: list[app_commands.Choice[int]] = []
    for category in bot.db.list_categories():
        for product in bot.db.list_products(category["key"]):
            label = f"{product['name_en']} (ID {product['id']})"
            if needle in label.casefold():
                matches.append(app_commands.Choice(name=label[:100], value=int(product["id"])))
                if len(matches) >= 25:
                    return matches
    return matches


@bot.tree.command(name="license_take", description="Remove a product license from a member (Moderators)")
@app_commands.describe(member="Member losing the license", product_id="Product from the catalog")
async def license_take(interaction: discord.Interaction, member: discord.Member, product_id: int) -> None:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return
    product = bot.db.product_by_id(product_id)
    if product is None:
        await interaction.response.send_message("Product ID not found. Choose a product from the catalog.", ephemeral=True)
        return
    # Remove either catalog-language spelling to support licenses created by older commands.
    removed_en = bot.db.remove_profile_product(member.id, str(product["name_en"]))
    removed_ru = bot.db.remove_profile_product(member.id, str(product["name_ru"]))
    if removed_en or removed_ru:
        await interaction.response.send_message(
            f"License **{discord.utils.escape_markdown(str(product['name_en']))}** (ID {product_id}) removed from {member.mention}.",
            ephemeral=True,
        )
    else:
        await interaction.response.send_message(
            f"{member.mention} does not have a license for **{discord.utils.escape_markdown(str(product['name_en']))}**.",
            ephemeral=True,
        )


@license_take.autocomplete("product_id")
async def license_take_product_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        return []
    needle = current.casefold()
    matches: list[app_commands.Choice[int]] = []
    for category in bot.db.list_categories():
        for product in bot.db.list_products(category["key"]):
            label = f"{product['name_en']} (ID {product['id']})"
            if needle in label.casefold():
                matches.append(app_commands.Choice(name=label[:100], value=int(product["id"])))
                if len(matches) >= 25:
                    return matches
    return matches


@bot.tree.command(name="ztech_ping", description="Check whether ZTech support bot commands are available")
async def ztech_ping(interaction: discord.Interaction) -> None:
    command_names = sorted(command.name for command in bot.tree.get_commands())
    await interaction.response.send_message(
        "ZTech Support Bot is online. Registered commands: " + ", ".join(command_names),
        ephemeral=True,
    )


@bot.tree.command(name="product_add", description="Add a product to the ZTech catalog")
@app_commands.describe(category="Category key, e.g. services", name_ru="Product name in Russian", name_en="Product name in English")
async def product_add(interaction: discord.Interaction, category: str, name_ru: str, name_en: str,
                      description_ru: str = "", description_en: str = "") -> None:
    if not await check_catalog_admin(interaction):
        return
    if not bot.db.get_category(category.lower()):
        await interaction.response.send_message(tr("en", "category_missing"), ephemeral=True)
        return
    ok = bot.db.add_product(category.lower(), name_ru, name_en, description_ru, description_en)
    await interaction.response.send_message(tr("en", "product_added") if ok else "A product with that name already exists.", ephemeral=True)


@product_add.autocomplete("category")
async def product_add_category_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    needle = current.casefold()
    choices = []
    for row in bot.db.list_categories():
        label = f"{row['name_en']} ({row['key']})"
        if not needle or needle in row["key"].casefold() or needle in row["name_en"].casefold() or needle in row["name_ru"].casefold():
            choices.append(app_commands.Choice(name=label[:100], value=row["key"]))
        if len(choices) >= 25:
            break
    return choices


@bot.tree.command(name="product_remove", description="Remove a product from the ZTech catalog")
@app_commands.describe(category="Category key", exact_name="Exact Russian or English product name")
async def product_remove(interaction: discord.Interaction, category: str, exact_name: str) -> None:
    if not await check_catalog_admin(interaction):
        return
    ok = bot.db.remove_product(category.lower(), exact_name)
    await interaction.response.send_message(tr("en", "product_removed") if ok else tr("en", "product_missing"), ephemeral=True)


@product_remove.autocomplete("category")
async def product_remove_category_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    needle = current.casefold()
    choices = []
    for row in bot.db.list_categories():
        if not needle or needle in row["key"].casefold() or needle in row["name_en"].casefold() or needle in row["name_ru"].casefold():
            choices.append(app_commands.Choice(name=f"{row['name_en']} ({row['key']})"[:100], value=row["key"]))
        if len(choices) >= 25:
            break
    return choices


@bot.tree.command(name="product_availability", description="Enable or disable ordering for a catalog product")
@app_commands.describe(category="Choose an existing catalog category", product="Choose a product", available="Whether customers can order this product")
async def product_availability(interaction: discord.Interaction, category: str, product: str, available: bool) -> None:
    if not await check_catalog_admin(interaction):
        return
    try:
        product_id = int(product)
    except (TypeError, ValueError):
        await interaction.response.send_message(tr("en", "product_missing"), ephemeral=True)
        return
    updated = bot.db.set_product_availability(category.lower(), product_id, available)
    if updated is None:
        await interaction.response.send_message(tr("en", "product_missing"), ephemeral=True)
        return
    product_name = updated["name_en"]
    status_text = tr("en", "product_status_available" if available else "product_status_unavailable")
    await interaction.response.send_message(
        tr("en", "product_availability_updated", product=product_name, status=status_text),
        ephemeral=True,
    )


@product_availability.autocomplete("category")
async def product_availability_category_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    needle = current.casefold()
    choices = []
    for row in bot.db.list_categories():
        if not needle or needle in row["key"].casefold() or needle in row["name_en"].casefold() or needle in row["name_ru"].casefold():
            choices.append(app_commands.Choice(name=f"{row['name_en']} ({row['key']})"[:100], value=row["key"]))
        if len(choices) >= 25:
            break
    return choices


@product_availability.autocomplete("product")
async def product_availability_product_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    category_key = getattr(interaction.namespace, "category", "")
    if not category_key:
        return []
    needle = current.casefold()
    choices = []
    for row in bot.db.list_products(str(category_key)):
        if not needle or needle in row["name_en"].casefold() or needle in row["name_ru"].casefold():
            suffix = " · available" if row["is_available"] else " · disabled"
            label = f"{row['name_en']} / {row['name_ru']}{suffix}"
            choices.append(app_commands.Choice(name=label[:100], value=str(row["id"])))
        if len(choices) >= 25:
            break
    return choices


@bot.tree.command(name="category_add", description="Add a bilingual product category")
@app_commands.describe(key="Short key, e.g. liveries", name_ru="Russian category name", name_en="English category name")
async def category_add(interaction: discord.Interaction, key: str, name_ru: str, name_en: str) -> None:
    if not await check_catalog_admin(interaction):
        return
    key = re.sub(r"[^a-z0-9_-]", "", key.lower())[:40]
    if not key:
        await interaction.response.send_message("Category key must contain English letters or numbers.", ephemeral=True)
        return
    ok = bot.db.add_category(key, name_ru, name_en)
    await interaction.response.send_message(tr("en", "category_added") if ok else tr("en", "category_used"), ephemeral=True)


@bot.tree.command(name="category_remove", description="Remove a product category")
@app_commands.describe(key="Category key")
async def category_remove(interaction: discord.Interaction, key: str) -> None:
    if not await check_catalog_admin(interaction):
        return
    found, removed = bot.db.remove_category(key.lower())
    if not found:
        text = tr("en", "category_missing")
    elif not removed:
        text = tr("en", "category_in_use")
    else:
        text = tr("en", "category_removed")
    await interaction.response.send_message(text, ephemeral=True)


@bot.tree.command(name="catalog", description="Show the current ZTech product catalog")
async def catalog(interaction: discord.Interaction) -> None:
    if not await check_catalog_admin(interaction):
        return
    embed = make_embed("en", "ZTech Catalog", "Current categories and products")
    for category in bot.db.list_categories():
        products = bot.db.list_products(category["key"])
        lines = [
            f"• {'✅' if p['is_available'] else '⛔'} {p['name_en']} / {p['name_ru']}"
            for p in products[:15]
        ]
        value = "\n".join(lines) if lines else "—"
        if len(products) > 15:
            value += f"\n…and {len(products) - 15} more"
        embed.add_field(name=f"{category['key']} · {category['name_en']}", value=value[:1024], inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


class CloseConfirmView(discord.ui.View):
    """Two-step confirmation for closing a ticket."""
    def __init__(self, ticket_no: int) -> None:
        super().__init__(timeout=120)
        self.ticket_no = ticket_no
        self.add_item(ActionButton(label="Close", style=discord.ButtonStyle.danger,
                                   action=self.confirm, row=0,
                                   custom_id=f"ztech:close:confirm:{ticket_no}"))
        self.add_item(ActionButton(label="No", style=discord.ButtonStyle.secondary,
                                   action=self.cancel, row=0,
                                   custom_id=f"ztech:close:cancel:{ticket_no}"))

    async def cancel(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content=tr("en", "close_cancelled"), embed=None, view=None)

    async def confirm(self, interaction: discord.Interaction) -> None:
        row = bot.db.ticket_by_number(self.ticket_no)
        if row is None or row["status"] != "open":
            await interaction.response.send_message(tr("en", "close_not_open"), ephemeral=True)
            return
        if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
            await interaction.response.send_message(tr(row["lang"], "admin_only"), ephemeral=True)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.id != int(row["channel_id"]):
            await interaction.response.send_message(tr(row["lang"], "ticket_not_found"), ephemeral=True)
            return
        guild = interaction.guild
        member = await bot.get_member(guild, int(row["user_id"])) if guild else None
        try:
            if member:
                overwrite = channel.overwrites_for(member)
                overwrite.view_channel = True
                overwrite.send_messages = False
                overwrite.add_reactions = False
                await channel.set_permissions(member, overwrite=overwrite, reason="ZTech ticket closed")
            await channel.edit(name=f"closed-{self.ticket_no:04d}")
        except discord.HTTPException:
            log.exception("Failed to close ZTech ticket #%04d", self.ticket_no)
            await interaction.response.send_message("Could not close the ticket. Check bot permissions.", ephemeral=True)
            return

        bot.db.update_ticket_status(self.ticket_no, "closed")
        lang = row["lang"]
        await channel.send(embed=make_embed(lang, tr(lang, "closed_title"), tr(lang, "ticket_closed_notice")))
        user_embed = make_embed(
            lang, tr(lang, "closed_title"),
            tr(lang, "closed_text", number=f"{self.ticket_no:04d}"),
        )
        await bot.notify_user(int(row["user_id"]), lang, user_embed)
        bot.flows.pop(int(row["user_id"]), None)
        await interaction.response.edit_message(content=tr(lang, "command_closed"), embed=None, view=None)


class RetrieveProductSelect(discord.ui.Select):
    def __init__(self, owner_id: int, products: list[sqlite3.Row], lang: str):
        self.owner_id = owner_id
        self.lang = lang
        options = [discord.SelectOption(
            label=(row["name_ru"] if lang == "ru" else row["name_en"])[:100],
            value=str(row["id"]),
        ) for row in products[:25]]
        super().__init__(placeholder="Выберите товар / Select a product", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Это меню открыто другим пользователем.", ephemeral=interaction.guild is not None)
            return
        product_id = int(self.values[0])
        product = bot.db.product_by_id(product_id)
        if product is None or not bot.db.user_owns_product(self.owner_id, product):
            await interaction.response.send_message("Лицензия на этот товар не найдена. / No license found.", ephemeral=interaction.guild is not None)
            return
        stored = bot.db.storage_file(product_id)
        if stored is None:
            await interaction.response.send_message("Файл этого товара ещё не загружен командой поддержки. / The file has not been uploaded yet.", ephemeral=interaction.guild is not None)
            return
        file_path = Path(stored["stored_path"]).resolve()
        storage_root = (Path(os.getenv("DATA_DIR", "/app/data")) / "storage").resolve()
        if storage_root not in file_path.parents or not file_path.is_file():
            await interaction.response.send_message("Файл товара сейчас недоступен. Сообщите модератору. / Product file is unavailable.", ephemeral=interaction.guild is not None)
            return
        safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", str(stored["original_filename"]))[:120] or "product.zip"
        try:
            await interaction.response.send_message(
                content=(f"Ваш файл **{product['name_ru']}** из ZTech. / "
                         f"Your ZTech product file: **{product['name_en']}**."),
                file=discord.File(str(file_path), filename=safe_name),
                ephemeral=interaction.guild is not None,
            )
        except discord.Forbidden:
            if not interaction.response.is_done():
                await interaction.response.send_message("Discord запретил отправку файла. Проверьте настройки личных сообщений.", ephemeral=interaction.guild is not None)
        except discord.HTTPException:
            if not interaction.response.is_done():
                await interaction.response.send_message("Discord не смог отправить файл. Попробуйте позже.", ephemeral=interaction.guild is not None)



class RetrieveCategorySelect(discord.ui.Select):
    def __init__(self, owner_id: int, categories: list[sqlite3.Row], lang: str):
        self.owner_id = owner_id
        self.lang = lang
        options = [discord.SelectOption(label=(row["name_ru"] if lang == "ru" else row["name_en"])[:100], value=row["key"])
                   for row in categories[:25]]
        super().__init__(placeholder="Выберите категорию / Select a category", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Это меню открыто другим пользователем.", ephemeral=interaction.guild is not None)
            return
        products = [p for p in bot.db.list_products(self.values[0])
                    if bot.db.user_owns_product(self.owner_id, p)]
        products = [p for p in products if bot.db.storage_file(int(p["id"])) is not None]
        if not products:
            await interaction.response.send_message("В этой категории нет доступных вам файлов. / No downloadable licensed files in this category.", ephemeral=interaction.guild is not None)
            return
        await interaction.response.send_message(
            "Выберите купленный товар. / Select your purchased product.",
            view=RetrieveProductView(self.owner_id, products, self.lang),
            ephemeral=interaction.guild is not None,
        )


class RetrieveCategoryView(discord.ui.View):
    def __init__(self, owner_id: int, categories: list[sqlite3.Row], lang: str):
        super().__init__(timeout=180)
        self.add_item(RetrieveCategorySelect(owner_id, categories, lang))


class RetrieveProductView(discord.ui.View):
    def __init__(self, owner_id: int, products: list[sqlite3.Row], lang: str):
        super().__init__(timeout=180)
        self.add_item(RetrieveProductSelect(owner_id, products, lang))


@bot.tree.command(name="retrieve", description="Open ZTech product retrieval")
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def retrieve_command(interaction: discord.Interaction) -> None:
    lang = "ru" if str(interaction.locale).lower().startswith("ru") else "en"
    if interaction.guild is not None:
        if bot.user is None:
            await interaction.response.send_message("Бот ещё запускается. Попробуйте позже.", ephemeral=True)
            return
        # Discord URL buttons cannot directly open a newly-created DM channel for
        # every viewer. The bot profile link opens the bot profile, from which the
        # member can open a DM; /retrieve is then run in that DM.
        dm_url = f"https://discord.com/users/{bot.user.id}"
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(
            label="Открыть ЛС с ZTech",
            style=discord.ButtonStyle.link,
            url=dm_url,
        ))
        embed = discord.Embed(
            title="Получение купленного товара | ZTech",
            description=(
                "Нажмите кнопку ниже, откройте личные сообщения с ботом и отправьте `/retrieve`. "
                "Выберите категорию и товар — бот пришлёт ZIP/RAR-файл прямо в личный чат.\n\n"
                "Click below to open a DM with the bot, then run `/retrieve`. Choose your category and product, "
                "and the bot will send the ZIP/RAR file directly in the DM."
            ),
            color=BRAND_COLOR,
        )
        await interaction.response.send_message(embed=embed, view=view)
        return

    categories = bot.db.list_categories()
    if not categories:
        await interaction.response.send_message("Каталог пока пуст. / The catalog is empty.")
        return
    await interaction.response.send_message(
        "Выберите категорию товара. / Select a product category.",
        view=RetrieveCategoryView(interaction.user.id, categories, lang),
    )



@bot.tree.command(name="storage_add", description="Upload or replace a product ZIP/RAR file (Staff)")
@app_commands.describe(product_id="ID from the product catalog", file="ZIP or RAR archive, maximum 10 MB")
async def storage_add_command(interaction: discord.Interaction, product_id: int, file: discord.Attachment) -> None:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return
    product = bot.db.product_by_id(product_id)
    if product is None:
        await interaction.response.send_message("Product ID not found. Use the catalog product ID.", ephemeral=True)
        return
    # Discord attachment names can contain trailing whitespace; normalize the
    # name before checking the extension and report the exact rejection reason.
    upload_name = Path(file.filename or "").name.strip()
    upload_size = int(file.size or 0)
    suffix = Path(upload_name).suffix.casefold()
    if suffix not in {".zip", ".rar"}:
        await interaction.response.send_message(
            f"This file was rejected because its extension is not supported. "
            f"Received filename: `{upload_name or '(empty)'}`. "
            "Please upload a `.zip` or `.rar` archive.",
            ephemeral=True,
        )
        return
    if upload_size > MAX_PRODUCT_ZIP_BYTES:
        await interaction.response.send_message(
            f"This file was rejected because Discord reports its size as "
            f"{upload_size / (1024 * 1024):.2f} MB; the limit is 10 MB.",
            ephemeral=True,
        )
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        data = await file.read()
        if len(data) > MAX_PRODUCT_ZIP_BYTES:
            await interaction.followup.send(
                f"The downloaded attachment is {len(data) / (1024 * 1024):.2f} MB; the limit is 10 MB.",
                ephemeral=True,
            )
            return
        if suffix == ".zip":
            valid_archive = zipfile.is_zipfile(io.BytesIO(data))
        else:
            # RAR4 and RAR5 signatures. We preserve the archive as uploaded;
            # extraction is not performed by the bot.
            valid_archive = data.startswith(b"Rar!\\x1a\\x07\\x00") or data.startswith(b"Rar!\\x1a\\x07\\x01\\x00")
        if not valid_archive:
            await interaction.followup.send(
                f"The file has a {suffix} name but its contents do not look like a valid {suffix[1:].upper()} archive. "
                "Please upload the original archive without renaming its extension.",
                ephemeral=True,
            )
            return
        storage_dir = Path(os.getenv("DATA_DIR", "/app/data")) / "storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        target = storage_dir / f"product_{product_id}{suffix}"
        temp = target.with_name(target.name + ".tmp")
        temp.write_bytes(data)
        temp.replace(target)
        # Remove a previous archive if its extension differs.
        for old_suffix in (".zip", ".rar"):
            old_path = storage_dir / f"product_{product_id}{old_suffix}"
            if old_path != target:
                old_path.unlink(missing_ok=True)
        bot.db.set_storage_file(product_id, str(target.resolve()), upload_name, len(data), interaction.user.id)
        await interaction.followup.send(
            f"{suffix[1:].upper()} saved for **{product['name_en']}** (ID {product_id}), {len(data):,} bytes. Existing file replaced.",
            ephemeral=True,
        )
    except Exception:
        log.exception("Failed to save product ZIP for product_id=%s", product_id)
        await interaction.followup.send("Could not save the archive. Check persistent storage permissions and logs.", ephemeral=True)


@storage_add_command.autocomplete("product_id")
async def storage_add_product_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        return []
    matches: list[app_commands.Choice[int]] = []
    for category in bot.db.list_categories():
        for product in bot.db.list_products(category["key"]):
            label = f"{product['name_en']} (ID {product['id']})"
            if current.casefold() in label.casefold():
                matches.append(app_commands.Choice(name=label[:100], value=int(product["id"])))
                if len(matches) >= 25:
                    return matches
    return matches


@bot.tree.command(name="storage_remove", description="Remove a product ZIP/RAR file (Staff)")
async def storage_remove_command(interaction: discord.Interaction, product_id: int) -> None:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return
    row = bot.db.remove_storage_file(product_id)
    if row is None:
        await interaction.response.send_message("No stored ZIP found for that product ID.", ephemeral=True)
        return
    try:
        Path(row["stored_path"]).unlink(missing_ok=True)
    except OSError:
        log.exception("Could not remove stored ZIP for product_id=%s", product_id)
    await interaction.response.send_message(f"Stored ZIP for product ID {product_id} removed.", ephemeral=True)


@bot.tree.command(name="storage_list", description="List product ZIP/RAR files in storage (Staff)")
async def storage_list_command(interaction: discord.Interaction) -> None:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return
    with bot.db.connect() as conn:
        rows = conn.execute("""SELECT p.id, p.name_en, s.original_filename, s.file_size
            FROM storage_files s JOIN products p ON p.id=s.product_id ORDER BY p.name_en COLLATE NOCASE""").fetchall()
    if not rows:
        await interaction.response.send_message("Storage is empty.", ephemeral=True)
        return
    lines = [f"**ID {r['id']} — {r['name_en']}** · {r['original_filename']} · {r['file_size']:,} bytes" for r in rows]
    await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True)


WORKFLOW_STATUSES = {
    "awaiting_payment": ("Ждёт оплаты", "Awaiting payment"),
    "in_progress": ("Принят в работу", "In progress"),
    "completing": ("Завершаем", "Being completed"),
    "completed": ("Выполнен", "Completed"),
}


def workflow_status_text(key: str) -> str:
    ru, en = WORKFLOW_STATUSES.get(key, WORKFLOW_STATUSES["in_progress"])
    return f"{ru} / {en}"


@bot.tree.command(name="ticket_status", description="Change the customer-facing workflow status of this ticket (Staff)")
@app_commands.choices(status=[
    app_commands.Choice(name="Ждёт оплаты / Awaiting payment", value="awaiting_payment"),
    app_commands.Choice(name="Принят в работу / In progress", value="in_progress"),
    app_commands.Choice(name="Завершаем / Being completed", value="completing"),
    app_commands.Choice(name="Выполнен / Completed", value="completed"),
])
async def ticket_status_command(interaction: discord.Interaction, status: str) -> None:
    if not isinstance(interaction.user, discord.Member) or not bot.has_staff_role(interaction.user):
        await interaction.response.send_message(tr("en", "admin_only"), ephemeral=True)
        return
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message("Use this command inside a ticket channel.", ephemeral=True)
        return
    ticket = bot.db.ticket_by_channel(interaction.channel.id)
    if ticket is None:
        await interaction.response.send_message("This channel is not a ZTech ticket.", ephemeral=True)
        return
    if status not in WORKFLOW_STATUSES:
        await interaction.response.send_message("Unknown workflow status.", ephemeral=True)
        return
    bot.db.update_ticket_workflow_status(int(ticket["ticket_no"]), status)
    label = workflow_status_text(status)
    embed = make_embed(ticket["lang"], f"Ticket #{int(ticket['ticket_no']):04d} · Status", f"Current status: **{label}**")
    await interaction.channel.send(embed=embed)
    await interaction.response.send_message(f"Ticket status updated: **{label}**", ephemeral=True)
    await bot.notify_user(int(ticket["user_id"]), ticket["lang"], embed, interaction.channel)


@bot.tree.command(name="ticket_status_view", description="View the current status of this ticket")
async def ticket_status_view_command(interaction: discord.Interaction) -> None:
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message("Use this command inside your ticket channel.", ephemeral=True)
        return
    ticket = bot.db.ticket_by_channel(interaction.channel.id)
    if ticket is None or int(ticket["user_id"]) != interaction.user.id:
        await interaction.response.send_message("This ticket does not belong to you.", ephemeral=True)
        return
    label = workflow_status_text(ticket["workflow_status"] if "workflow_status" in ticket.keys() else "in_progress")
    await interaction.response.send_message(f"**Ticket #{int(ticket['ticket_no']):04d}**\nCurrent status: **{label}**", ephemeral=True)


@bot.tree.command(name="close", description="Close this ZTech ticket")
async def close_ticket(interaction: discord.Interaction) -> None:
    row = await staff_and_ticket(interaction)
    if row is None:
        return
    if row["status"] != "open":
        await interaction.response.send_message(tr(row["lang"], "close_not_open"), ephemeral=True)
        return
    number = int(row["ticket_no"])
    embed = make_embed(
        row["lang"], tr(row["lang"], "close_confirm_title"),
        tr(row["lang"], "close_confirm_text", number=f"{number:04d}"),
        color=ZTECH_PALETTE["orange"],
    )
    await interaction.response.send_message(embed=embed, view=CloseConfirmView(number), ephemeral=True)


@bot.tree.command(name="open", description="Reopen a closed ZTech ticket")
async def open_ticket(interaction: discord.Interaction) -> None:
    row = await staff_and_ticket(interaction)
    if row is None:
        return
    if row["status"] != "closed":
        await interaction.response.send_message(tr(row["lang"], "open_requires_closed"), ephemeral=True)
        return
    channel = interaction.channel
    assert isinstance(channel, discord.TextChannel)
    guild = interaction.guild
    member = await bot.get_member(guild, int(row["user_id"])) if guild else None
    try:
        if member:
            overwrite = channel.overwrites_for(member)
            overwrite.view_channel = True
            overwrite.send_messages = True
            overwrite.read_message_history = True
            overwrite.attach_files = True
            overwrite.embed_links = True
            await channel.set_permissions(member, overwrite=overwrite, reason="ZTech ticket reopened")
        number = int(row["ticket_no"])
        flag = "🇷🇺" if row["lang"] == "ru" else "🇬🇧"
        base = slugify(row["channel_base"])
        await channel.edit(name=f"{flag}-{base}-{number:04d}")
    except discord.HTTPException:
        log.exception("Failed to reopen ZTech ticket #%04d", row["ticket_no"])
        await interaction.response.send_message("Could not reopen the ticket. Check bot permissions.", ephemeral=True)
        return

    bot.db.update_ticket_status(int(row["ticket_no"]), "open")
    lang = row["lang"]
    number = int(row["ticket_no"])
    await channel.send(embed=make_embed(lang, tr(lang, "reopened_title"), tr(lang, "command_opened")))
    user_embed = make_embed(lang, tr(lang, "reopened_title"), tr(lang, "reopened_text", number=f"{number:04d}"))
    await bot.notify_user(int(row["user_id"]), lang, user_embed, channel)
    await interaction.response.send_message(tr(lang, "command_opened"), ephemeral=True)


@bot.tree.command(name="delete", description="Delete a closed ZTech ticket channel")
async def delete_ticket(interaction: discord.Interaction) -> None:
    row = await staff_and_ticket(interaction)
    if row is None:
        return

    # A rejected application is already terminal and has never been opened for the customer.
    if row["status"] not in {"closed", "declined"}:
        await interaction.response.send_message(
            tr(row["lang"], "delete_requires_close"), ephemeral=True
        )
        return

    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message(
            tr(row["lang"], "ticket_not_found"), ephemeral=True
        )
        return

    ticket_no = int(row["ticket_no"])
    user_id = int(row["user_id"])

    # Discord requires the initial interaction response within ~3 seconds.
    # Acknowledge it BEFORE the deliberate 3-second deletion delay. Do not call
    # interaction.response.send_message() again after the wait: that would try
    # to acknowledge the same interaction twice / after its token has expired
    # and can produce 404 Unknown interaction (10062).
    await interaction.response.send_message(
        tr(row["lang"], "delete_wait"), ephemeral=True
    )

    await asyncio.sleep(3)
    try:
        await channel.delete(reason=f"ZTech ticket #{ticket_no:04d} deleted by staff")
    except discord.NotFound:
        # The channel is already gone; keep the persistent ticket record in sync.
        log.info("Ticket channel for #%04d was already deleted", ticket_no)
    except discord.Forbidden:
        log.exception("Missing permissions to delete ZTech ticket #%04d", ticket_no)
        try:
            await interaction.edit_original_response(
                content="Не удалось удалить канал: проверьте право бота Manage Channels."
            )
        except discord.HTTPException:
            log.warning("Could not update the ephemeral delete status for ticket #%04d", ticket_no)
        return
    except discord.HTTPException:
        log.exception("Could not delete ZTech ticket #%04d", ticket_no)
        try:
            await interaction.edit_original_response(
                content="Не удалось удалить тикет из-за ошибки Discord API. Проверьте логи бота."
            )
        except discord.HTTPException:
            log.warning("Could not update the ephemeral delete status for ticket #%04d", ticket_no)
        return

    bot.db.update_ticket_status(ticket_no, "deleted")
    bot.flows.pop(user_id, None)
    log.info("ZTech ticket #%04d deleted", ticket_no)


@bot.tree.command(name="transcript", description="Archive a text transcript of a closed ZTech ticket")
async def transcript_ticket(interaction: discord.Interaction) -> None:
    row = await staff_and_ticket(interaction)
    if row is None:
        return
    if row["status"] != "closed":
        await interaction.response.send_message(
            tr(row["lang"], "transcript_closed_only"), ephemeral=True
        )
        return

    channel = interaction.channel
    assert isinstance(channel, discord.TextChannel)

    archive_channel: discord.abc.GuildChannel | discord.Thread | None = None
    if PRODUCTS_ADMIN_CHANNEL_ID:
        archive_channel = bot.get_channel(PRODUCTS_ADMIN_CHANNEL_ID)
        if archive_channel is None:
            try:
                archive_channel = await bot.fetch_channel(PRODUCTS_ADMIN_CHANNEL_ID)
            except discord.HTTPException:
                archive_channel = None
    if not isinstance(archive_channel, discord.TextChannel) or archive_channel.guild.id != channel.guild.id:
        await interaction.response.send_message(
            tr(row["lang"], "transcript_admin_channel_missing"), ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    ticket_no = int(row["ticket_no"])
    lines = [
        f"ZTech ticket #{ticket_no:04d}",
        f"User ID: {row['user_id']}",
        f"Type: {row['kind']}",
        f"Category: {row['category_key']}",
        f"Product: {row['product_name']}",
        f"Status: {row['status']}",
        f"Created: {row['created_at']}",
        f"Closed: {row['closed_at']}",
        "=" * 72,
        "",
    ]
    async for msg in channel.history(limit=None, oldest_first=True):
        timestamp = msg.created_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        lines.append(f"[{timestamp}] {msg.author} (ID: {msg.author.id})")
        if msg.content:
            lines.append(msg.content)
        for emb in msg.embeds:
            if emb.title:
                lines.append(f"[EMBED TITLE] {emb.title}")
            if emb.description:
                lines.append(f"[EMBED] {emb.description}")
            for field in emb.fields:
                lines.append(f"[FIELD] {field.name}: {field.value}")
        for attachment in msg.attachments:
            lines.append(f"[ATTACHMENT] {attachment.filename}: {attachment.url}")
        lines.append("")

    filename = f"ZTech-transcript-{ticket_no:04d}.txt"
    transcript_file = discord.File(io.BytesIO("\n".join(lines).encode("utf-8")), filename=filename)
    archive_embed = make_embed(
        row["lang"],
        f"ZTech · Ticket #{ticket_no:04d}",
        f"Transcript archive\nCustomer ID: `{row['user_id']}`\nTicket type: `{row['kind']}`\nChannel: {channel.mention}",
        color=BRAND_COLOR,
    )
    try:
        archived_message = await archive_channel.send(
            embed=archive_embed,
            file=transcript_file,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.Forbidden:
        log.exception("Missing permission to upload transcript for ticket #%04d", ticket_no)
        await interaction.followup.send(
            tr(row["lang"], "transcript_admin_channel_missing"), ephemeral=True
        )
        return
    except discord.HTTPException:
        log.exception("Could not upload transcript for ticket #%04d", ticket_no)
        await interaction.followup.send(
            "Discord could not upload the transcript. Check the bot logs and channel upload permissions.",
            ephemeral=True,
        )
        return

    ticket_notice = make_embed(
        row["lang"],
        tr(row["lang"], "transcript_saved_title"),
        tr(
            row["lang"],
            "transcript_saved_text",
            number=f"{ticket_no:04d}",
            channel=archive_channel.mention,
            url=archived_message.jump_url,
        ),
        color=BRAND_COLOR,
    )
    try:
        await channel.send(embed=ticket_notice)
    except discord.HTTPException:
        log.exception("Transcript uploaded but could not post archive link in ticket #%04d", ticket_no)
    await interaction.followup.send(
        tr(row["lang"], "transcript_archived", number=f"{ticket_no:04d}"),
        ephemeral=True,
    )


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    log.exception("Application command error", exc_info=error)
    message = "Something went wrong. Check the bot logs or try again."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass


async def main() -> None:
    if not TOKEN:
        raise RuntimeError("Set BOT_TOKEN (or DISCORD_BOT_TOKEN) in the host environment variables.")
    if not GUILD_ID:
        raise RuntimeError("Set GUILD_ID to your ZTech Discord server ID.")
    if not TICKETS_CATEGORY_ID:
        raise RuntimeError("Set TICKETS_CATEGORY_ID to the category where ticket channels should be created.")
    if not STAFF_ROLE_ID:
        raise RuntimeError("Set STAFF_ROLE_ID to your support staff role ID.")
    async with bot:
        await bot.start(TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
