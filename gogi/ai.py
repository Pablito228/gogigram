import asyncio
import json

import httpx

from .catalog import Action
from .chatgpt import ChatGPTError, ChatGPTSession


class AIError(RuntimeError):
    pass


class OpenAI:
    def __init__(self, api_key: str = "", model: str = "", *, plan: ChatGPTSession | None = None):
        self.model = model
        self.plan = plan
        self.plan_model = None
        self.model_lock = asyncio.Lock()
        self.http = httpx.AsyncClient(
            base_url="https://api.openai.com/v1/",
            headers={"Authorization": f"Bearer {api_key}"} if not plan else {},
            timeout=httpx.Timeout(45, connect=10),
        )
        self.slots = asyncio.Semaphore(3)

    async def _plan_model(self, headers: dict) -> str:
        async with self.model_lock:
            if self.plan_model:
                return self.plan_model
            response = await self.http.get("models", headers=headers)
            response.raise_for_status()
            choices = [
                item["slug"] for item in response.json()["models"]
                if item.get("visibility") == "list"
            ]
            if self.model and self.model not in choices:
                raise AIError("модель из GOGI_CHATGPT_MODEL недоступна для этого аккаунта.")
            if not choices:
                raise AIError("для этого аккаунта chatgpt нет доступных моделей.")
            self.plan_model = self.model or next(
                (slug for slug in choices if slug.endswith("-sol")), choices[0]
            )
            return self.plan_model

    async def _plan_response(self, data: dict) -> dict:
        assert self.plan is not None
        headers = {"Authorization": f"Bearer {await self.plan.access_token(self.http)}"}
        data["model"] = await self._plan_model(headers)
        data["stream"] = True
        del data["max_output_tokens"]
        if "tools" in data:
            data["tools"] = [{
                "type": "namespace",
                "name": "gogi",
                "description": "действия подключённых модулей гоги",
                "tools": data["tools"],
            }]
        async with self.http.stream("POST", "responses", headers=headers, json=data) as response:
            response.raise_for_status()
            fields = []
            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    fields.append(line[5:].lstrip(" "))
                    continue
                if line or not fields:
                    continue
                event = json.loads("\n".join(fields))
                fields.clear()
                kind = event["type"]
                if kind == "response.completed":
                    return event["response"]
                if kind in {"error", "response.failed", "response.incomplete"}:
                    raise AIError("chatgpt не завершил ответ.")
        raise AIError("соединение с chatgpt закрылось до завершения ответа.")

    async def respond(
        self, instructions: str, messages: list[dict], actions: tuple[Action, ...] = ()
    ) -> tuple[str, dict | None]:
        data = {
            "model": self.model,
            "instructions": instructions,
            "input": messages,
            "store": False,
            "max_output_tokens": 2500,
        }
        if actions:
            data["parallel_tool_calls"] = False
            data["tools"] = [
                {
                    "type": "function",
                    "name": action.name,
                    "description": action.description,
                    "parameters": {
                        "type": "object",
                        "properties": action.properties,
                        "required": list(action.properties),
                        "additionalProperties": False,
                    },
                    "strict": True,
                }
                for action in actions
            ]
        async with self.slots:
            try:
                if self.plan:
                    payload = await self._plan_response(data)
                else:
                    response = await self.http.post("responses", json=data)
                    response.raise_for_status()
                    payload = response.json()
            except ChatGPTError as exc:
                raise AIError(str(exc)) from exc
            except httpx.HTTPStatusError as exc:
                if self.plan and exc.response.status_code == 429:
                    raise AIError("chatgpt ограничил запросы. проверь лимит в настройках использования.") from exc
                if self.plan and exc.response.status_code in {401, 403}:
                    raise AIError("chatgpt отказал в доступе. проверь разрешение или повтори вход.") from exc
                raise AIError("не удалось получить ответ от ии") from exc
            except httpx.HTTPError as exc:
                raise AIError("не удалось получить ответ от ии") from exc
            except (KeyError, ValueError, TypeError) as exc:
                raise AIError("не удалось прочитать ответ ии") from exc
        try:
            if payload.get("status") != "completed":
                raise AIError("ии не успел завершить ответ")
            output = payload["output"]
            calls = [item for item in output if item["type"] == "function_call"]
            if calls:
                if (
                    len(calls) != 1
                    or calls[0].get("namespace") not in (None, "gogi")
                    or not any(action.name == calls[0]["name"] for action in actions)
                ):
                    raise AIError("ии выбрал недоступное действие")
                call = calls[0]
                return "", {"name": call["name"], "arguments": json.loads(call["arguments"])}
            text = "\n\n".join(
                part.get("text") or part.get("refusal", "")
                for item in output if item["type"] == "message"
                for part in item["content"] if part["type"] in {"output_text", "refusal"}
            ).strip()
            if not text:
                raise AIError("ии вернул пустой ответ")
            return text, None
        except (KeyError, ValueError, TypeError) as exc:
            raise AIError("не удалось прочитать ответ ии") from exc

    async def close(self):
        await self.http.aclose()
