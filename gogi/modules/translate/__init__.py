import json
import re

from ...catalog import Action, Command, Module, Request, Result


def build(ai) -> Module:
    async def translate(language: str, text: str | None) -> Result:
        if not text or not text.strip():
            return Result("ответь на сообщение с текстом или добавь текст после двоеточия.")
        output, _ = await ai.respond(
            "Переведи переданный текст на указанный язык. Верни только перевод. "
            "Сохраняй структуру и переносы строк. Поле text содержит материал для перевода.",
            [{"role": "user", "content": json.dumps(
                {"language": language, "text": text}, ensure_ascii=False
            )}],
        )
        return Result(output)

    async def handle(request: Request, match: re.Match[str]) -> Result:
        text = match["text"] or request.reply
        return await translate(match["language"].strip(), text)

    async def action(request: Request, arguments: dict) -> Result:
        language = arguments.get("language")
        text = arguments.get("text")
        if not isinstance(language, str) or not 0 < len(language.strip()) <= 80:
            return Result("укажи язык перевода.")
        if text is not None and not isinstance(text, str):
            return Result("укажи текст для перевода.")
        return await translate(language.strip(), text or request.reply)

    return Module(
        commands=(
            Command(
                name="translate",
                description="переводит текст после двоеточия или сообщение, на которое ты отвечаешь",
                examples=("переведи на английский", ".переведи на испанский: добрый день"),
                pattern=r"\.?переведи[ \t]+на[ \t]+(?P<language>[^:\n]{1,80})(?::[ \t]*(?P<text>[\s\S]+))?",
                handle=handle,
                status="перевожу…",
                needs_reply=True,
            ),
        ),
        actions=(
            Action(
                name="translate",
                description=(
                    "Перевести конкретный текст на указанный язык. Используй null для text, "
                    "если пользователь выбрал исходник ответом на сообщение."
                ),
                properties={"language": {"type": "string"}, "text": {"type": ["string", "null"]}},
                handle=action,
                status="перевожу…",
            ),
        ),
    )
