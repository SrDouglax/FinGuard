from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import types

from app.agent import FinGuardAgent, MissingApiKeyError
from app.config import FirebaseConfig, Settings
from app.database import FinanceDatabase
from app.server import create_app
from app.tools import FinanceToolkit


def _test_settings(tmp_path: Path, *, api_key: str = "test-key") -> Settings:
    return Settings(
        gemini_api_key=api_key,
        gemini_model="gemini-3.5-flash-lite",
        storage_backend="sqlite",
        firebase=FirebaseConfig(
            api_key="test-fb-key",
            auth_domain="nerd-f7f06.firebaseapp.com",
            project_id="nerd-f7f06",
            storage_bucket="nerd-f7f06.firebasestorage.app",
            messaging_sender_id="133626817865",
            app_id="1:133626817865:web:c2f16f93994b4e97b27e98",
            measurement_id="G-LFM8JTQJ39",
        ),
        data_dir=tmp_path,
        outputs_dir=tmp_path / "outputs",
        db_path=tmp_path / "test.db",
    )


@dataclass
class _FakeCandidate:
    content: types.Content


class _FakeResponse:
    def __init__(
        self,
        *,
        text: str | None = None,
        function_calls: list[types.FunctionCall] | None = None,
    ) -> None:
        parts: list[types.Part] = []
        if text:
            parts.append(types.Part.from_text(text=text))
        if function_calls:
            for fc in function_calls:
                parts.append(types.Part(function_call=fc))
        self.candidates = [_FakeCandidate(content=types.Content(role="model", parts=parts))]
        self.function_calls = function_calls or []
        self.text = text


class _FakeModels:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: Any, config: Any) -> _FakeResponse:
        self.calls.append({"model": model, "contents_len": len(contents), "config": config})
        return self._responses.pop(0)


class _FakeGeminiClient:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.models = _FakeModels(responses)


def test_todas_as_ferramentas_sao_validas_para_google_genai(tmp_path: Path) -> None:
    db = FinanceDatabase(tmp_path / "schema.db")
    tk = FinanceToolkit(db, tmp_path / "outputs")
    dummy_client = genai.Client(api_key="dummy-key-for-schema-check")

    declarations = [
        types.FunctionDeclaration.from_callable(client=dummy_client._api_client, callable=fn)
        for fn in tk.as_callables()
    ]
    assert len(declarations) == 7
    names = {d.name for d in declarations}
    assert "registrar_despesa" in names
    assert "criar_lembrete_pagamento" in names
    assert "exportar_relatorio_mensal" in names


def test_agent_executa_loop_multi_step_de_function_calling(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    db = FinanceDatabase(settings.db_path)
    tk = FinanceToolkit(db, settings.outputs_dir)
    today = date.today().isoformat()

    fake_client = _FakeGeminiClient(
        [
            _FakeResponse(
                function_calls=[
                    types.FunctionCall(
                        id="call_1",
                        name="definir_limite_categoria",
                        args={"categoria": "alimentacao", "limite_mensal": 200.0},
                    ),
                    types.FunctionCall(
                        id="call_2",
                        name="registrar_despesa",
                        args={
                            "descricao": "Supermercado Dia",
                            "valor": 220.0,
                            "categoria": "alimentacao",
                            "data": today,
                            "forma_pagamento": "pix",
                        },
                    ),
                ]
            ),
            _FakeResponse(
                function_calls=[
                    types.FunctionCall(
                        id="call_3",
                        name="exportar_relatorio_mensal",
                        args={"formato": "csv"},
                    )
                ]
            ),
            _FakeResponse(
                text="Registrei R$ 220,00 em alimentação (estourou o limite de R$ 200,00) e exportei seu CSV!"
            ),
        ]
    )

    agent = FinGuardAgent(settings, tk, client=fake_client)
    result = agent.chat("Defina limite de 200 em alimentação, lance 220 no mercado e exporte CSV.")

    assert result.steps == 3
    assert len(result.tool_calls) == 3
    assert result.tool_calls[1].result["orcamento_categoria"]["status"] == "estourado"
    assert len(db.search_expenses()) == 1
    assert len(list(settings.outputs_dir.glob("*.csv"))) == 1


def test_agent_exige_api_key_quando_sem_cliente(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path, api_key="")
    db = FinanceDatabase(settings.db_path)
    tk = FinanceToolkit(db, settings.outputs_dir)
    agent = FinGuardAgent(settings, tk)

    with pytest.raises(MissingApiKeyError):
        agent.chat("Olá Clara")


def test_api_fastapi_end_to_end_e_firebase_config(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    fake_client = _FakeGeminiClient(
        [
            _FakeResponse(
                function_calls=[
                    types.FunctionCall(
                        id="call_api_1",
                        name="criar_lembrete_pagamento",
                        args={
                            "titulo": "Boleto Energia",
                            "valor": 185.0,
                            "data_vencimento": "2026-12-18",
                            "categoria": "moradia",
                        },
                    )
                ]
            ),
            _FakeResponse(text="Lembrete do Boleto Energia criado com arquivo .ics pronto!"),
        ]
    )

    app = create_app(settings, client=fake_client)
    client = TestClient(app)

    assert client.get("/").status_code == 200
    fb_cfg = client.get("/api/firebase-config").json()
    assert fb_cfg["projectId"] == "nerd-f7f06"

    health = client.get("/api/health").json()
    assert health["api_key_configured"] is True
    assert health["firebase_project_id"] == "nerd-f7f06"
    assert len(health["tools"]) == 7

    chat_res = client.post("/api/chat", json={"message": "Lembrete boleto energia 185 dia 18/12"})
    assert chat_res.status_code == 200
    body = chat_res.json()
    assert len(body["tool_calls"]) == 1
    assert len(body["dashboard"]["lembretes"]) == 1

    filename = body["dashboard"]["arquivos"][0]["name"]
    dl = client.get(f"/api/files/{filename}")
    assert dl.status_code == 200
    assert "BEGIN:VCALENDAR" in dl.text

    seed = client.post("/api/demo/seed")
    assert seed.status_code == 200
    assert seed.json()["dashboard"]["quantidade_despesas"] >= 5

    reset = client.post("/api/reset")
    assert reset.status_code == 200
    assert reset.json()["dashboard"]["quantidade_despesas"] == 0
