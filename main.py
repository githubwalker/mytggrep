import asyncio
import html
import signal
import time
import traceback

# Python 3.14+: asyncio.get_event_loop() no longer creates a loop automatically,
# while Pyrogram 2.0.x calls it at import time. Create the loop beforehand.
asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, enums, filters
from pyrogram.errors import Unauthorized
from pyrogram.handlers import MessageHandler

from config import env_int, env_list, env_required, to_chat_id
from html_splitter import split_html
from text_filter import filter_text

API_ID = env_int("API_ID")
API_HASH = env_required("API_HASH")
BOT_TOKEN = env_required("BOT_TOKEN")
CHANNELS_TO_MONITOR = [to_chat_id(c) for c in env_list("CHANNELS_TO_MONITOR")]
MY_DESTINATION = to_chat_id(env_required("MY_DESTINATION"))

MAX_MESSAGE_LENGTH = 4096

# Supervisor: restart both clients on failure, with exponential backoff
START_TIMEOUT = 120  # Pyrogram retries connecting forever on its own; give up and restart after this
STOP_TIMEOUT = 30
WATCHDOG_INTERVAL = 60  # how often to check that the clients can still talk to Telegram
WATCHDOG_TIMEOUT = 30
WATCHDOG_MAX_FAILURES = 3  # consecutive failed checks before a restart
BACKOFF_MIN = 5
BACKOFF_MAX = 300  # long pauses also help with "429 transport flood"
HEALTHY_RUN = 600  # a run this long resets the backoff


if not CHANNELS_TO_MONITOR:
    raise SystemExit("Configuration error: CHANNELS_TO_MONITOR is empty")



def create_clients() -> tuple[Client, Client]:
    """Fresh clients for every (re)start: Pyrogram's Client.stop() drops the registered handlers."""
    app = Client("my_account", api_id=API_ID, api_hash=API_HASH)
    # The bot only sends; it must be an admin of MY_DESTINATION with posting rights.
    bot = Client("mygrep_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

    async def on_message(_, message):
        await forward_matched_messages(bot, message)

    app.add_handler(MessageHandler(on_message, filters.chat(CHANNELS_TO_MONITOR) & filters.text))
    return app, bot


async def forward_matched_messages(bot, message):
    # The OpenAI client is synchronous: run the filters in a thread so Pyrogram keeps receiving messages
    if not await asyncio.to_thread(filter_text, message.text):
        return

    source_name = message.chat.title or message.chat.username or str(message.chat.id)
    header = f'📍 <a href="{html.escape(message.link)}">{html.escape(source_name)}</a>'
    author = author_html(message)
    if author:
        header += f"\n👤 {author}"
    text = f"{header}\n\n{message.text.html}"

    # disable_notification is NOT set: bot messages notify subscribers (that's the point).
    # Long texts are split into valid-HTML chunks, preserving all formatting.
    for chunk in split_html(text, MAX_MESSAGE_LENGTH):
        await bot.send_message(
            MY_DESTINATION,
            chunk,
            parse_mode=enums.ParseMode.HTML,
            disable_web_page_preview=True,
        )
    print(f"Message from '{source_name}' passed PRELIMINARY_FILTER and AI_FILTER and was sent to channel {MY_DESTINATION}")


def author_html(message) -> str | None:
    """Author of the message as HTML: a link to the profile when the author has a public username."""
    if message.from_user:
        user = message.from_user
        name = " ".join(filter(None, [user.first_name, user.last_name])) or user.username or str(user.id)
        username = user.username
    elif message.sender_chat:
        if message.sender_chat.id == message.chat.id and not message.author_signature:
            return None
        name = message.author_signature or message.sender_chat.title
        username = message.sender_chat.username
    else:
        return None
    if not name:
        return None
    if username:
        return f'<a href="https://t.me/{html.escape(username)}">{html.escape(name)}</a>'
    return html.escape(name)


async def watchdog(clients):
    """Return once the clients have failed WATCHDOG_MAX_FAILURES checks in a row.

    Pyrogram reconnects in background tasks; when that fails it neither raises nor exits,
    it just stays disconnected. A cheap API call with a timeout detects that.
    """
    failures = 0
    while True:
        await asyncio.sleep(WATCHDOG_INTERVAL)
        try:
            for client in clients:
                await asyncio.wait_for(client.get_me(), WATCHDOG_TIMEOUT)
        except Unauthorized:
            raise
        except Exception as e:
            failures += 1
            print(f"Watchdog: health check failed ({failures}/{WATCHDOG_MAX_FAILURES}): {e!r}", flush=True)
            if failures >= WATCHDOG_MAX_FAILURES:
                return
        else:
            failures = 0


async def stop_quietly(client):
    try:
        if client.is_connected:
            await asyncio.wait_for(client.stop(), STOP_TIMEOUT)
    except Exception as e:
        print(f"Error while stopping {client.name}: {e!r}", flush=True)


async def run_once(stop_event) -> bool:
    """Run the clients until a shutdown signal (returns True) or a failure (returns False or raises)."""
    clients = create_clients()
    try:
        for client in clients:
            await asyncio.wait_for(client.start(), START_TIMEOUT)
        print("Started successfully! Monitoring the configured channels...", flush=True)

        stop_task = asyncio.create_task(stop_event.wait())
        watchdog_task = asyncio.create_task(watchdog(clients))
        try:
            await asyncio.wait([stop_task, watchdog_task], return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop_task.cancel()
            watchdog_task.cancel()
        if watchdog_task.done() and not watchdog_task.cancelled() and watchdog_task.exception():
            raise watchdog_task.exception()
        return stop_event.is_set()
    finally:
        for client in reversed(clients):
            await stop_quietly(client)


async def main():
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    backoff = BACKOFF_MIN
    while not stop_event.is_set():
        started_at = time.monotonic()
        try:
            if await run_once(stop_event):
                break
            print("Clients lost connection to Telegram.", flush=True)
        except Unauthorized:
            # The session was revoked or the bot token is wrong: restarting won't help
            raise
        except Exception:
            print("Clients failed:", flush=True)
            traceback.print_exc()

        if time.monotonic() - started_at >= HEALTHY_RUN:
            backoff = BACKOFF_MIN
        print(f"Restarting in {backoff} s...", flush=True)
        try:
            await asyncio.wait_for(stop_event.wait(), backoff)
        except TimeoutError:
            pass
        backoff = min(backoff * 2, BACKOFF_MAX)

    print("Stopped.", flush=True)


if __name__ == "__main__":
    asyncio.get_event_loop().run_until_complete(main())
