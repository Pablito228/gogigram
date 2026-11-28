import argparse
import asyncio
import logging
import os
from contextlib import nullcontext
from pathlib import Path

from dotenv import load_dotenv
from filelock import FileLock, Timeout
from telethon import TelegramClient

from .ai import AIError, OpenAI
from .bot import Bot
from .chatgpt import ChatGPTError, ChatGPTSession
from .memory import Memory
from .telegram import bind


async def _expire_memory(memory: Memory):
    while True:
        await asyncio.sleep(3600)
        memory.prune()


async def main(*, login_only: bool = False, chatgpt_login: bool = False, chatgpt_check: bool = False):
    load_dotenv()
    os.umask(0o077)
    data = Path(os.getenv("GOGI_DATA_DIR", "data"))
    use_plan = os.getenv("GOGI_AI_PROVIDER", "openai") == "chatgpt"
    if chatgpt_login or chatgpt_check or (use_plan and not login_only):
        data.mkdir(parents=True, exist_ok=True)
        plan = ChatGPTSession(data)
        lock = FileLock(data / ".chatgpt.lock", timeout=0)
    else:
        plan = None
        lock = nullcontext()
    try:
        with lock:
            if chatgpt_login:
                await plan.sign_in()
            elif chatgpt_check:
                ai = _make_ai(plan)
                try:
                    await ai.respond("ответь словом «ок».", [{"role": "user", "content": "проверка"}])
                    print(f"запрос через тариф chatgpt прошёл. модель: {ai.plan_model}")
                finally:
                    await ai.close()
            else:
                await _run_telegram(data, login_only, plan)
    except Timeout as exc:
        raise SystemExit("сессия chatgpt занята. останови другой процесс гоги и повтори.") from exc
    except (AIError, ChatGPTError) as exc:
        raise SystemExit(str(exc)) from exc


def _make_ai(plan: ChatGPTSession | None) -> OpenAI:
    if plan:
        if not plan.path.is_file():
            raise ChatGPTError("сначала выполни python -m gogi --chatgpt-login.")
        plan.host_id()
        return OpenAI(model=os.getenv("GOGI_CHATGPT_MODEL", ""), plan=plan)
    return OpenAI(os.environ["OPENAI_API_KEY"], os.getenv("OPENAI_MODEL", "gpt-4.1-mini"))


async def _run_telegram(data: Path, login_only: bool, plan: ChatGPTSession | None):
    required = ("TELEGRAM_API_ID", "TELEGRAM_API_HASH")
    if not login_only and not plan:
        required += ("OPENAI_API_KEY",)
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise SystemExit(f"заполни настройки в .env: {', '.join(missing)}")
    try:
        api_id = int(os.environ["TELEGRAM_API_ID"])
    except ValueError:
        raise SystemExit("TELEGRAM_API_ID должен быть числом") from None

    data.mkdir(parents=True, exist_ok=True)
    if login_only:
        async with TelegramClient(str(data / "telegram"), api_id, os.environ["TELEGRAM_API_HASH"]):
            logging.getLogger(__name__).info("сессия telegram сохранена")
        return

    ai = _make_ai(plan)
    try:
        memory = Memory(data / "memory.sqlite3")
        try:
            bot = Bot(ai, memory)
            async with TelegramClient(str(data / "telegram"), api_id, os.environ["TELEGRAM_API_HASH"]) as client:
                me = await client.get_me()
                bind(client, bot, me.id)
                pruning = asyncio.create_task(_expire_memory(memory))
                try:
                    logging.getLogger(__name__).info("гоги запущен")
                    await client.run_until_disconnected()
                finally:
                    pruning.cancel()
                    await asyncio.gather(pruning, return_exceptions=True)
        finally:
            memory.close()
    finally:
        await ai.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="юзербот gogigram")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true", help="войти в telegram и сохранить сессию")
    mode.add_argument("--chatgpt-login", action="store_true", help="подключить тариф chatgpt")
    mode.add_argument("--chatgpt-check", action="store_true", help="проверить запрос через тариф chatgpt")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main(login_only=args.login, chatgpt_login=args.chatgpt_login, chatgpt_check=args.chatgpt_check))
