from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Iterator

from google import genai
from google.genai import types

from app.config import Settings
from app.persona import build_system_instruction
from app.tools import FinanceToolkit


@dataclass
class ToolExecution:
    name: str
    args: dict[str, Any]
    result: dict[str, Any]
    duration_ms: float
    ok: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentTurnResult:
    reply: str
    tool_calls: list[ToolExecution] = field(default_factory=list)
    thoughts: list[str] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""
    steps: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "reply": self.reply,
            "tool_calls": [tc.to_dict() for tc in self.tool_calls],
            "thoughts": list(self.thoughts),
            "trace": list(self.trace),
            "model": self.model,
            "steps": self.steps,
        }


class MissingApiKeyError(RuntimeError):
    """Lançada quando GEMINI_API_KEY não está configurada."""


class FinGuardAgent:
    """Agente autônomo Gemini com persona definida, pensamento e loop de Function Calling."""

    def __init__(
        self,
        settings: Settings,
        toolkit: FinanceToolkit,
        *,
        client: Any | None = None,
        max_tool_steps: int = 8,
    ) -> None:
        self.settings = settings
        self.toolkit = toolkit
        self._client = client
        self.max_tool_steps = max_tool_steps
        self.history: list[types.Content] = []
        self._tool_map = toolkit.as_map()

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.settings.gemini_api_key:
            raise MissingApiKeyError(
                "GEMINI_API_KEY não configurada. Verifique o arquivo .env na raiz do projeto."
            )
        self._client = genai.Client(api_key=self.settings.gemini_api_key)
        return self._client

    def reset_conversation(self) -> None:
        self.history.clear()

    def _build_config(self) -> types.GenerateContentConfig:
        return types.GenerateContentConfig(
            system_instruction=build_system_instruction(),
            tools=self.toolkit.as_callables(),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True
            ),
            thinking_config=types.ThinkingConfig(
                include_thoughts=True,
                thinking_budget=1024,
            ),
            temperature=0.3,
        )

    def _execute_tool(self, name: str, raw_args: dict[str, Any] | None) -> ToolExecution:
        args = dict(raw_args or {})
        started = time.perf_counter()
        fn = self._tool_map.get(name)
        if fn is None:
            duration = round((time.perf_counter() - started) * 1000, 2)
            return ToolExecution(
                name=name,
                args=args,
                result={"status": "erro", "mensagem": f"Ferramenta desconhecida: {name}"},
                duration_ms=duration,
                ok=False,
            )

        try:
            output = fn(**args)
            if not isinstance(output, dict):
                output = {"status": "sucesso", "valor": output}
            ok = output.get("status") != "erro"
        except Exception as exc:  # noqa: BLE001
            output = {"status": "erro", "mensagem": f"Falha ao executar {name}: {exc}"}
            ok = False

        duration = round((time.perf_counter() - started) * 1000, 2)
        return ToolExecution(
            name=name,
            args=args,
            result=output,
            duration_ms=duration,
            ok=ok,
        )

    @staticmethod
    def _extract_function_calls(response: Any) -> list[Any]:
        if getattr(response, "function_calls", None):
            return list(response.function_calls)

        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            return []
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        return [p.function_call for p in parts if getattr(p, "function_call", None)]

    @staticmethod
    def _extract_thoughts(response: Any) -> list[str]:
        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            return []
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        thoughts: list[str] = []
        for p in parts:
            if getattr(p, "thought", False) and getattr(p, "text", None):
                cleaned = p.text.strip()
                if cleaned:
                    thoughts.append(cleaned)
        return thoughts

    @staticmethod
    def _extract_text(response: Any) -> str:
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            content = getattr(candidates[0], "content", None)
            parts = getattr(content, "parts", None) or []
            if parts:
                chunks = [
                    p.text
                    for p in parts
                    if getattr(p, "text", None) and not getattr(p, "thought", False)
                ]
                joined = "\n".join(chunks).strip()
                if joined:
                    return joined

        text = getattr(response, "text", None)
        if text:
            return text.strip()
        return ""

    def chat_stream(self, user_message: str) -> Iterator[dict[str, Any]]:
        """Processa uma mensagem emitindo eventos de pensamento, chamada de ferramentas e resposta final."""
        message = user_message.strip()
        if not message:
            empty_result = AgentTurnResult(
                reply="Pode me dizer qual gasto, limite ou relatório você quer organizar hoje?",
                model=self.settings.gemini_model,
                steps=0,
            )
            yield {"type": "done", "result": empty_result.to_dict()}
            return

        client = self._get_client()
        config = self._build_config()

        self.history.append(
            types.Content(role="user", parts=[types.Part.from_text(text=message)])
        )

        executed_tools: list[ToolExecution] = []
        collected_thoughts: list[str] = []
        trace: list[dict[str, Any]] = []
        steps = 0

        for step in range(1, self.max_tool_steps + 1):
            steps = step
            response = client.models.generate_content(
                model=self.settings.gemini_model,
                contents=self.history,
                config=config,
            )

            candidates = getattr(response, "candidates", None) or []
            if candidates and getattr(candidates[0], "content", None) is not None:
                self.history.append(candidates[0].content)

            for thought_text in self._extract_thoughts(response):
                collected_thoughts.append(thought_text)
                trace.append({"type": "thought", "text": thought_text})
                yield {"type": "thought", "text": thought_text}

            function_calls = self._extract_function_calls(response)
            if not function_calls:
                reply = self._extract_text(response) or (
                    "Ação concluída! Me diga se quiser consultar o resumo ou exportar um relatório."
                )
                final_result = AgentTurnResult(
                    reply=reply,
                    tool_calls=executed_tools,
                    thoughts=collected_thoughts,
                    trace=trace,
                    model=self.settings.gemini_model,
                    steps=steps,
                )
                yield {"type": "done", "result": final_result.to_dict()}
                return

            response_parts: list[types.Part] = []
            for fc in function_calls:
                fc_name = getattr(fc, "name", "")
                fc_args = dict(getattr(fc, "args", None) or {})
                fc_id = getattr(fc, "id", None)

                yield {"type": "tool_call", "name": fc_name, "args": fc_args}

                execution = self._execute_tool(fc_name, fc_args)
                executed_tools.append(execution)
                trace.append(
                    {
                        "type": "tool",
                        "name": fc_name,
                        "args": execution.args,
                        "result": execution.result,
                        "ok": execution.ok,
                    }
                )
                yield {
                    "type": "tool_result",
                    "name": fc_name,
                    "args": execution.args,
                    "result": execution.result,
                    "ok": execution.ok,
                }

                part_kwargs: dict[str, Any] = {
                    "name": fc_name,
                    "response": {"result": execution.result},
                }
                if fc_id is not None:
                    part_kwargs["id"] = fc_id
                response_parts.append(types.Part.from_function_response(**part_kwargs))

            self.history.append(types.Content(role="user", parts=response_parts))

        limit_result = AgentTurnResult(
            reply=(
                "Executei várias ações seguidas e atingi o limite de etapas por turno. "
                "Peça um resumo mensal se quiser conferir o estado atual."
            ),
            tool_calls=executed_tools,
            thoughts=collected_thoughts,
            trace=trace,
            model=self.settings.gemini_model,
            steps=steps,
        )
        yield {"type": "done", "result": limit_result.to_dict()}

    def chat(self, user_message: str) -> AgentTurnResult:
        """Processa uma mensagem do usuário executando quantas ferramentas forem necessárias."""
        final_dict: dict[str, Any] | None = None
        for event in self.chat_stream(user_message):
            if event.get("type") == "done":
                final_dict = event["result"]

        if final_dict is None:
            return AgentTurnResult(
                reply="Ação concluída!",
                model=self.settings.gemini_model,
                steps=0,
            )

        return AgentTurnResult(
            reply=final_dict["reply"],
            tool_calls=[ToolExecution(**tc) for tc in final_dict.get("tool_calls", [])],
            thoughts=list(final_dict.get("thoughts", [])),
            trace=list(final_dict.get("trace", [])),
            model=final_dict.get("model", self.settings.gemini_model),
            steps=int(final_dict.get("steps", 1)),
        )
