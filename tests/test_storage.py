from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from google.genai import types

from app.config import FirebaseConfig, Settings
from app.server import create_app
from app.storage import MemoryDatabase


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="test-key",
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
        db_path=tmp_path / "storage_test.db",
    )


@dataclass
class _FakeCandidate:
    content: types.Content


class _FakeResponse:
    def __init__(
        self,
        *,
        text: str | None = None,
        thoughts: list[str] | None = None,
        function_calls: list[types.FunctionCall] | None = None,
    ) -> None:
        parts: list[types.Part] = []
        for th in thoughts or []:
            parts.append(types.Part(text=th, thought=True))
        if text:
            parts.append(types.Part(text=text, thought=False))
        for fc in function_calls or []:
            parts.append(types.Part(function_call=fc))
        self.candidates = [_FakeCandidate(content=types.Content(role="model", parts=parts))]
        self.function_calls = function_calls or []
        self.text = text


class _FakeModels:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)

    def generate_content(self, *, model: str, contents: Any, config: Any) -> _FakeResponse:
        return self._responses.pop(0)


class _FakeGeminiClient:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.models = _FakeModels(responses)


def test_memory_database_crud_e_snapshot_roundtrip() -> None:
    repo = MemoryDatabase()
    today = date.today().isoformat()

    repo.set_budget("alimentacao", 600.0)
    exp = repo.add_expense(
        descricao="Padaria Central",
        valor=32.50,
        categoria="alimentacao",
        data=today,
        forma_pagamento="pix",
    )
    repo.add_reminder(
        titulo="Aluguel",
        valor=1800.0,
        data_vencimento=today,
        categoria="moradia",
        arquivo_ics="aluguel.ics",
    )

    assert len(repo.list_all_expenses()) == 1
    assert repo.get_category_month_total("alimentacao", date.today().year, date.today().month) == 32.50

    snap = repo.export_snapshot()
    restored = MemoryDatabase.from_snapshot(snap)
    assert len(restored.list_all_expenses()) == 1
    assert len(restored.list_budgets()) == 1
    assert len(restored.list_reminders()) == 1

    # Importação repetida é idempotente
    dup_counts = restored.import_snapshot(snap, replace=False)
    assert dup_counts["despesas"] == 0
    assert dup_counts["lembretes"] == 0
    assert len(restored.list_all_expenses()) == 1

    assert restored.delete_expense(exp["id"]) is not None
    assert len(restored.list_all_expenses()) == 0


def test_migracao_automatica_entre_sqlite_nuvem_e_navegador(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    fake_firestore = MemoryDatabase(backend_name="firebase_firestore")
    app = create_app(settings, firestore_repository=fake_firestore)
    client = TestClient(app)

    # Popula no modo Padrão (SQLite)
    seed = client.post("/api/demo/seed", json={"storage_mode": "sqlite"})
    assert seed.status_code == 200
    initial_count = seed.json()["dashboard"]["quantidade_despesas"]
    assert initial_count >= 5

    # Migra Padrão -> Nuvem (Firebase mock)
    sw1 = client.post(
        "/api/storage/switch",
        json={"from_mode": "sqlite", "to_mode": "firestore", "migrate": True},
    )
    assert sw1.status_code == 200
    body1 = sw1.json()
    assert body1["active_mode"] == "firestore"
    assert body1["migrated_counts"]["despesas"] == initial_count
    assert body1["migrated_counts"]["orcamentos"] == 4
    assert body1["migrated_counts"]["lembretes"] == 1
    assert len(fake_firestore.list_all_expenses()) == initial_count

    # Migra Nuvem -> Navegador
    sw2 = client.post(
        "/api/storage/switch",
        json={"from_mode": "firestore", "to_mode": "browser", "migrate": True},
    )
    assert sw2.status_code == 200
    body2 = sw2.json()
    assert body2["active_mode"] == "browser"
    assert body2["browser_state"] is not None
    assert len(body2["browser_state"]["despesas"]) == initial_count
    assert body2["dashboard"]["quantidade_despesas"] == initial_count

    # Migra Navegador -> Padrão novamente (sem duplicar!)
    sw3 = client.post(
        "/api/storage/switch",
        json={
            "from_mode": "browser",
            "to_mode": "sqlite",
            "migrate": True,
            "browser_state": body2["browser_state"],
        },
    )
    assert sw3.status_code == 200
    body3 = sw3.json()
    assert body3["active_mode"] == "sqlite"
    assert body3["migrated_counts"]["despesas"] == 0
    assert body3["dashboard"]["quantidade_despesas"] == initial_count


def test_modo_navegador_e_streaming_com_pensamento(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    today = date.today().isoformat()
    fake_client = _FakeGeminiClient(
        [
            _FakeResponse(
                thoughts=["Vou registrar a despesa de R$ 55,00 no banco atual."],
                function_calls=[
                    types.FunctionCall(
                        id="fc_1",
                        name="registrar_despesa",
                        args={
                            "descricao": "Almoço Executivo",
                            "valor": 55.0,
                            "categoria": "alimentacao",
                            "data": today,
                            "forma_pagamento": "pix",
                        },
                    )
                ],
            ),
            _FakeResponse(
                thoughts=["Despesa gravada, agora monto a resposta final em Markdown."],
                text="Pronto! Registrei **Almoço Executivo** de **R$ 55,00**.",
            ),
        ]
    )

    fake_firestore = MemoryDatabase(backend_name="firebase_firestore")
    app = create_app(settings, client=fake_client, firestore_repository=fake_firestore)
    client = TestClient(app)

    # Executa streaming no modo browser
    with client.stream(
        "POST",
        "/api/chat/stream",
        json={
            "message": "Gastei 55 no almoço hoje no pix",
            "storage_mode": "browser",
            "browser_state": None,
        },
    ) as stream_res:
        assert stream_res.status_code == 200
        events = [json.loads(line) for line in stream_res.iter_lines() if line.strip()]

    types_seen = [e["type"] for e in events]
    assert types_seen == ["thought", "tool_call", "tool_result", "thought", "done"]
    done_ev = events[-1]
    assert "Almoço Executivo" in done_ev["reply"]
    assert "Vou registrar" not in done_ev["reply"]
    assert done_ev["browser_state"] is not None
    assert len(done_ev["browser_state"]["despesas"]) == 1

    # Confirma que SQLite padrão NÃO foi alterado pelo modo navegador
    sqlite_dash = client.get("/api/dashboard?storage_mode=sqlite").json()
    assert sqlite_dash["quantidade_despesas"] == 0

    # Confirma que POST /api/dashboard lê o browser_state enviado
    browser_dash = client.post(
        "/api/dashboard",
        json={"storage_mode": "browser", "browser_state": done_ev["browser_state"]},
    ).json()
    assert browser_dash["quantidade_despesas"] == 1
    assert browser_dash["total_gasto"] == 55.0


def test_exportar_e_importar_json_e_csv(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    client.post("/api/demo/seed", json={"storage_mode": "sqlite"})

    # Export JSON & CSV
    exp_json = client.post("/api/data/export", json={"storage_mode": "sqlite", "format": "json"})
    assert exp_json.status_code == 200
    json_payload = exp_json.json()
    assert json_payload["counts"]["despesas"] >= 5

    exp_csv = client.get("/api/data/export?format=csv&storage_mode=sqlite")
    assert exp_csv.status_code == 200
    assert "attachment;" in exp_csv.headers["content-disposition"]
    assert "Supermercado" in exp_csv.text

    # Limpa e importa de volta via JSON
    client.post("/api/reset", json={"storage_mode": "sqlite"})
    assert client.get("/api/dashboard?storage_mode=sqlite").json()["quantidade_despesas"] == 0

    imp_json = client.post(
        "/api/data/import",
        json={
            "storage_mode": "sqlite",
            "format": "json",
            "content": json_payload["content"],
            "replace": True,
        },
    )
    assert imp_json.status_code == 200
    assert imp_json.json()["imported_counts"]["despesas"] >= 5

    # Importa CSV adicional por cima (merge)
    today = date.today().isoformat()
    csv_sample = f"Data;Descricao;Categoria;Forma de Pagamento;Valor (R$)\n{today};Livro Python;educacao;pix;89,90\n"
    imp_csv = client.post(
        "/api/data/import",
        json={
            "storage_mode": "sqlite",
            "format": "csv",
            "content": csv_sample,
            "replace": False,
        },
    )
    assert imp_csv.status_code == 200
    assert imp_csv.json()["imported_counts"]["despesas"] == 1
    assert imp_csv.json()["dashboard"]["quantidade_despesas"] >= 6

    # Arquivo inválido retorna 400
    bad_import = client.post(
        "/api/data/import",
        json={"storage_mode": "sqlite", "format": "json", "content": "{invalido"},
    )
    assert bad_import.status_code == 400
