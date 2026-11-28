import html
import logging

from telethon import errors, events

from .ai import AIError
from .bot import Bot
from .catalog import Result

log = logging.getLogger(__name__)
CHUNK_SIZE = 1700
OUTPUT_PREFIX = "\u2060"


def _topic(message) -> int:
    header = message.reply_to
    if header and header.forum_topic:
        return header.reply_to_top_id or header.reply_to_msg_id or 0
    return 0


def _render(command: str, result: Result):
    quote = ""
    if result.quote:
        excerpt = command[:300] + ("…" if len(command) > 300 else "")
        quote = f"<blockquote>{html.escape(excerpt)}</blockquote>\n\n"
    for offset in range(0, len(result.text), CHUNK_SIZE):
        chunk = html.escape(result.text[offset:offset + CHUNK_SIZE])
        yield quote + chunk if offset == 0 else chunk


def bind(client, bot: Bot, owner_id: int):
    @client.on(events.NewMessage(outgoing=True))
    async def on_message(event):
        if event.sender_id != owner_id or event.message.fwd_from or event.chat_id is None:
            return
        text = event.raw_text
        if not text or not bot.recognizes(text):
            return
        scope = f"{event.chat_id}:{_topic(event.message)}"
        status_message = None

        async def read_reply():
            message = await event.get_reply_message()
            return message.raw_text if message else None

        async def publish_first(markup: str):
            nonlocal status_message
            try:
                if status_message:
                    await status_message.edit(markup, parse_mode="html", link_preview=False)
                else:
                    await event.edit(markup, parse_mode="html", link_preview=False)
            except errors.MessageNotModifiedError:
                return
            except (errors.MessageAuthorRequiredError, errors.MessageEditTimeExpiredError,
                    errors.MessageIdInvalidError, errors.MediaCaptionTooLongError):
                # Keep new outgoing results from matching the command patterns.
                status_message = await event.reply(
                    OUTPUT_PREFIX + markup, parse_mode="html", link_preview=False
                )

        async def status(message: str):
            await publish_first(html.escape(message))

        try:
            result = await bot.run(text, scope, read_reply, status)
        except AIError as exc:
            log.warning("ошибка ии: %s", exc)
            result = Result(str(exc))
        except Exception:
            log.exception("ошибка обработки команды")
            result = Result("не удалось выполнить команду.")
        if result is not None:
            parts = iter(_render(text, result))
            try:
                await publish_first(next(parts))
                for part in parts:
                    await event.reply(OUTPUT_PREFIX + part, parse_mode="html", link_preview=False)
            except (errors.RPCError, OSError):
                log.exception("не удалось отправить результат")
