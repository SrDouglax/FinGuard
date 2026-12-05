from __future__ import annotations

from datetime import date
from pathlib import Path

from app.database import FinanceDatabase
from app.firestore_db import _decode_document, _encode_fields
from app.tools import FinanceToolkit


def _make_toolkit(tmp_path: Path) -> FinanceToolkit:
    db = FinanceDatabase(tmp_path / "test.db")
    return FinanceToolkit(db, tmp_path / "outputs")


def test_firestore_codec_roundtrip() -> None:
    sample = {
        "id": "exp_12345678",
        "descricao": "Supermercado",
        "valor": 149.9,
        "quantidade": 3,
        "ativo": True,
        "vazio": None,
        "meta": {"origem": "gemini", "tags": ["pix", "alimentacao"]},
    }
    encoded = _encode_fields(sample)
    decoded = _decode_document(
        {"name": "projects/nerd-f7f06/databases/(default)/documents/finguard_despesas/exp_12345678", **encoded}
    )
    assert decoded == sample


def test_registrar_despesa_e_alertas_de_orcamento(tmp_path: Path) -> None:
    tk = _make_toolkit(tmp_path)
    today = date.today().isoformat()

    lim = tk.definir_limite_categoria("alimentação", 500.0)
    assert lim["status"] == "sucesso"
    assert lim["orcamento"]["categoria"] == "alimentacao"

    r1 = tk.registrar_despesa("Mercado", 250.0, "supermercado", today, "Pix")
    assert r1["status"] == "sucesso"
    assert r1["despesa"]["categoria"] == "alimentacao"
    assert r1["orcamento_categoria"]["status"] == "ok"

    r2 = tk.registrar_despesa("Restaurante", 175.0, "alimentacao", today, "crédito")
    assert r2["orcamento_categoria"]["status"] == "atencao"
    assert r2["orcamento_categoria"]["percentual_usado"] == 85.0

    r3 = tk.registrar_despesa("iFood", 100.0, "alimentacao", today, "credito")
    assert r3["orcamento_categoria"]["status"] == "estourado"
    assert r3["orcamento_categoria"]["restante"] == -25.0


def test_buscar_e_remover_despesa(tmp_path: Path) -> None:
    tk = _make_toolkit(tmp_path)
    today = date.today().isoformat()

    created = tk.registrar_despesa("Uber aeroporto", 78.50, "transporte", today, "credito")
    tk.registrar_despesa("Farmácia Drogasil", 45.00, "saude", today, "debito")

    found = tk.buscar_lancamentos(texto="uber", valor_min=50.0)
    assert found["quantidade"] == 1
    assert found["total_encontrado"] == 78.50

    deleted = tk.remover_despesa(created["despesa"]["id"])
    assert deleted["status"] == "sucesso"

    after = tk.buscar_lancamentos(texto="uber")
    assert after["quantidade"] == 0


def test_criar_lembrete_gera_arquivo_ics_real(tmp_path: Path) -> None:
    tk = _make_toolkit(tmp_path)
    res = tk.criar_lembrete_pagamento("Internet Fibra", 129.90, "2026-12-20", "moradia")

    assert res["status"] == "sucesso"
    ics_path = Path(res["caminho_arquivo"])
    assert ics_path.exists()
    content = ics_path.read_text(encoding="utf-8")
    assert "BEGIN:VCALENDAR" in content
    assert "DTSTART;VALUE=DATE:20261220" in content
    assert "Internet Fibra" in content
    assert "BEGIN:VALARM" in content


def test_exportar_relatorio_gera_csv_e_markdown(tmp_path: Path) -> None:
    tk = _make_toolkit(tmp_path)
    tk.seed_demo_data()

    res = tk.exportar_relatorio_mensal(formato="ambos")
    assert res["status"] == "sucesso"
    assert len(res["arquivos_gerados"]) == 2

    types_created = {a["tipo"]: Path(a["caminho"]) for a in res["arquivos_gerados"]}
    assert types_created["csv"].exists()
    assert types_created["markdown"].exists()

    csv_text = types_created["csv"].read_text(encoding="utf-8-sig")
    assert "Descricao;Categoria;Forma de Pagamento" in csv_text
    assert "Supermercado" in csv_text

    md_text = types_created["markdown"].read_text(encoding="utf-8")
    assert "# Relatório Financeiro" in md_text
    assert "Gastos por Categoria" in md_text


def test_validacoes_de_entrada(tmp_path: Path) -> None:
    tk = _make_toolkit(tmp_path)
    assert tk.registrar_despesa("Item", -10, "outros")["status"] == "erro"
    assert tk.registrar_despesa("Item", 50, "outros", data="data-invalida")["status"] == "erro"
    assert tk.definir_limite_categoria("lazer", 0)["status"] == "erro"
    assert tk.remover_despesa("9999")["status"] == "erro"
