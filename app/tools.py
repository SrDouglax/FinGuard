from __future__ import annotations

import csv
import re
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

VALID_CATEGORIES = (
    "alimentacao",
    "transporte",
    "moradia",
    "saude",
    "lazer",
    "educacao",
    "assinaturas",
    "trabalho",
    "outros",
)

VALID_PAYMENT_METHODS = (
    "pix",
    "credito",
    "debito",
    "dinheiro",
    "boleto",
)

CATEGORY_ALIASES = {
    "comida": "alimentacao",
    "mercado": "alimentacao",
    "supermercado": "alimentacao",
    "restaurante": "alimentacao",
    "delivery": "alimentacao",
    "ifood": "alimentacao",
    "uber": "transporte",
    "combustivel": "transporte",
    "gasolina": "transporte",
    "aluguel": "moradia",
    "casa": "moradia",
    "conta": "moradia",
    "contas": "moradia",
    "internet": "moradia",
    "luz": "moradia",
    "agua": "moradia",
    "farmacia": "saude",
    "medico": "saude",
    "academia": "saude",
    "entretenimento": "lazer",
    "viagem": "lazer",
    "cinema": "lazer",
    "curso": "educacao",
    "livros": "educacao",
    "streaming": "assinaturas",
    "software": "assinaturas",
    "mei": "trabalho",
    "escritorio": "trabalho",
    "ferramentas": "trabalho",
}


def _normalize_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text.strip().lower())
    without_accents = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_accents)


def _normalize_category(categoria: str) -> str:
    norm = _normalize_text(categoria)
    if norm in VALID_CATEGORIES:
        return norm
    if norm in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[norm]
    return "outros"


def _normalize_payment(forma_pagamento: str) -> str:
    norm = _normalize_text(forma_pagamento)
    if "cred" in norm:
        return "credito"
    if "deb" in norm:
        return "debito"
    if "pix" in norm:
        return "pix"
    if "bol" in norm:
        return "boleto"
    if "din" in norm or "especie" in norm:
        return "dinheiro"
    return norm if norm in VALID_PAYMENT_METHODS else "pix"


def _parse_iso_date(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return date.today().isoformat()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(
        f"Data inválida '{raw}'. Utilize o formato YYYY-MM-DD (ex.: {date.today().isoformat()})."
    )


def _slugify(text: str) -> str:
    norm = _normalize_text(text)
    slug = re.sub(r"[^a-z0-9]+", "_", norm).strip("_")
    return slug[:40] or "item"


def _format_brl(value: float) -> str:
    formatted = f"{value:,.2f}"
    return "R$ " + formatted.replace(",", "X").replace(".", ",").replace("X", ".")


class FinanceToolkit:
    """Conjunto de ferramentas reais (Function Calling) conectadas ao Firebase Cloud Firestore."""

    def __init__(self, db: Any, outputs_dir: Path) -> None:
        self.db = db
        self.outputs_dir = outputs_dir
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

    def _evaluate_budget_status(
        self, categoria: str, year: int, month: int
    ) -> dict[str, Any]:
        budget = self.db.get_budget(categoria)
        gasto_atual = self.db.get_category_month_total(categoria, year, month)
        if not budget:
            return {
                "possui_limite": False,
                "gasto_atual_mes": gasto_atual,
                "status": "sem_limite",
            }

        limite = float(budget["limite_mensal"])
        percentual = round((gasto_atual / limite) * 100, 1) if limite > 0 else 0.0
        restante = round(limite - gasto_atual, 2)

        if percentual >= 100:
            status = "estourado"
        elif percentual >= 80:
            status = "atencao"
        else:
            status = "ok"

        return {
            "possui_limite": True,
            "limite_mensal": limite,
            "gasto_atual_mes": gasto_atual,
            "percentual_usado": percentual,
            "restante": restante,
            "status": status,
        }

    def registrar_despesa(
        self,
        descricao: str,
        valor: float,
        categoria: str,
        data: str = "",
        forma_pagamento: str = "pix",
    ) -> dict[str, Any]:
        """Registra uma nova despesa real no Firebase Firestore e verifica automaticamente o orçamento da categoria.

        Args:
            descricao: Descrição curta e clara do gasto (ex.: "Supermercado Assaí", "Corrida Uber").
            valor: Valor positivo em reais (ex.: 145.90).
            categoria: Categoria do gasto: alimentacao, transporte, moradia, saude, lazer, educacao, assinaturas, trabalho ou outros.
            data: Data da despesa no formato YYYY-MM-DD. Deixe vazio para usar a data de hoje.
            forma_pagamento: Forma de pagamento: pix, credito, debito, dinheiro ou boleto.
        """
        if not descricao or not descricao.strip():
            return {"status": "erro", "mensagem": "A descrição da despesa é obrigatória."}
        if valor <= 0:
            return {"status": "erro", "mensagem": "O valor da despesa deve ser maior que zero."}

        try:
            iso_date = _parse_iso_date(data)
        except ValueError as exc:
            return {"status": "erro", "mensagem": str(exc)}

        cat = _normalize_category(categoria)
        pay = _normalize_payment(forma_pagamento)
        saved = self.db.add_expense(
            descricao=descricao.strip(),
            valor=float(valor),
            categoria=cat,
            data=iso_date,
            forma_pagamento=pay,
        )

        dt = date.fromisoformat(iso_date)
        alerta = self._evaluate_budget_status(cat, dt.year, dt.month)

        result = {
            "status": "sucesso",
            "armazenamento": getattr(self.db, "backend_name", "firebase_firestore"),
            "despesa": saved,
            "orcamento_categoria": alerta,
        }
        self.db.log_action(
            "registrar_despesa",
            {
                "descricao": descricao.strip(),
                "valor": valor,
                "categoria": cat,
                "data": iso_date,
                "forma_pagamento": pay,
            },
            {"despesa_id": saved["id"], "status_orcamento": alerta["status"]},
        )
        return result

    def definir_limite_categoria(
        self,
        categoria: str,
        limite_mensal: float,
    ) -> dict[str, Any]:
        """Define ou atualiza o teto de gastos mensais (orçamento) para uma categoria específica no Firebase.

        Args:
            categoria: Categoria do orçamento: alimentacao, transporte, moradia, saude, lazer, educacao, assinaturas, trabalho ou outros.
            limite_mensal: Valor máximo mensal em reais (ex.: 800.0).
        """
        if limite_mensal <= 0:
            return {"status": "erro", "mensagem": "O limite mensal deve ser maior que zero."}

        cat = _normalize_category(categoria)
        saved = self.db.set_budget(cat, float(limite_mensal))
        today = date.today()
        situacao = self._evaluate_budget_status(cat, today.year, today.month)

        result = {
            "status": "sucesso",
            "orcamento": saved,
            "situacao_mes_atual": situacao,
        }
        self.db.log_action(
            "definir_limite_categoria",
            {"categoria": cat, "limite_mensal": limite_mensal},
            {"categoria": cat, "limite_mensal": limite_mensal, "status": situacao["status"]},
        )
        return result

    def _compute_monthly_summary(
        self,
        mes: int = 0,
        ano: int = 0,
    ) -> dict[str, Any]:
        today = date.today()
        target_month = mes if 1 <= mes <= 12 else today.month
        target_year = ano if ano >= 2000 else today.year

        expenses = self.db.get_expenses_for_month(target_year, target_month)
        budgets = {b["categoria"]: float(b["limite_mensal"]) for b in self.db.list_budgets()}
        reminders = self.db.list_reminders(target_year, target_month)

        total_gasto = round(sum(float(e["valor"]) for e in expenses), 2)
        by_category: dict[str, dict[str, Any]] = {}

        for exp in expenses:
            cat = exp["categoria"]
            entry = by_category.setdefault(
                cat, {"categoria": cat, "total": 0.0, "quantidade": 0}
            )
            entry["total"] = round(entry["total"] + float(exp["valor"]), 2)
            entry["quantidade"] += 1

        for cat in budgets:
            by_category.setdefault(
                cat, {"categoria": cat, "total": 0.0, "quantidade": 0}
            )

        categorias_detalhadas: list[dict[str, Any]] = []
        alertas: list[str] = []
        for cat, info in sorted(
            by_category.items(), key=lambda kv: kv[1]["total"], reverse=True
        ):
            participacao = (
                round((info["total"] / total_gasto) * 100, 1) if total_gasto > 0 else 0.0
            )
            limite = budgets.get(cat)
            status = "sem_limite"
            percentual_limite = None
            restante = None
            if limite is not None:
                percentual_limite = round((info["total"] / limite) * 100, 1)
                restante = round(limite - info["total"], 2)
                if percentual_limite >= 100:
                    status = "estourado"
                    alertas.append(
                        f"Categoria '{cat}' estourou o limite ({percentual_limite}% de {_format_brl(limite)})."
                    )
                elif percentual_limite >= 80:
                    status = "atencao"
                    alertas.append(
                        f"Categoria '{cat}' atingiu {percentual_limite}% do limite ({_format_brl(limite)})."
                    )
                else:
                    status = "ok"

            categorias_detalhadas.append(
                {
                    "categoria": cat,
                    "total": info["total"],
                    "quantidade": info["quantidade"],
                    "participacao_pct": participacao,
                    "limite_mensal": limite,
                    "percentual_limite": percentual_limite,
                    "restante": restante,
                    "status_orcamento": status,
                }
            )

        maior_despesa = max(expenses, key=lambda x: float(x["valor"])) if expenses else None

        return {
            "status": "sucesso",
            "periodo": f"{target_year:04d}-{target_month:02d}",
            "total_gasto": total_gasto,
            "quantidade_despesas": len(expenses),
            "maior_despesa": maior_despesa,
            "por_categoria": categorias_detalhadas,
            "alertas": alertas,
            "lembretes_no_mes": reminders,
            "_mes": target_month,
            "_ano": target_year,
        }

    def consultar_resumo_mensal(
        self,
        mes: int = 0,
        ano: int = 0,
    ) -> dict[str, Any]:
        """Consulta o balanço financeiro completo do mês no Firebase, somando gastos por categoria e comparando com os limites.

        Args:
            mes: Número do mês (1 a 12). Use 0 para o mês atual.
            ano: Ano com 4 dígitos (ex.: 2026). Use 0 para o ano atual.
        """
        summary = self._compute_monthly_summary(mes, ano)
        target_month = summary.pop("_mes")
        target_year = summary.pop("_ano")
        self.db.log_action(
            "consultar_resumo_mensal",
            {"mes": target_month, "ano": target_year},
            {
                "periodo": summary["periodo"],
                "total_gasto": summary["total_gasto"],
                "alertas": len(summary["alertas"]),
            },
        )
        return summary

    def buscar_lancamentos(
        self,
        categoria: str = "",
        texto: str = "",
        valor_min: float = 0.0,
        valor_max: float = 0.0,
        limite: int = 20,
    ) -> dict[str, Any]:
        """Busca despesas específicas registradas no banco de dados com filtros opcionais.

        Args:
            categoria: Filtrar por categoria (opcional).
            texto: Palavra-chave na descrição (opcional).
            valor_min: Valor mínimo em reais (0 para ignorar).
            valor_max: Valor máximo em reais (0 para ignorar).
            limite: Quantidade máxima de resultados (padrão 20).
        """
        cat = _normalize_category(categoria) if categoria.strip() else ""
        items = self.db.search_expenses(
            categoria=cat,
            texto=texto.strip(),
            valor_min=float(valor_min),
            valor_max=float(valor_max),
            limite=int(limite),
        )
        total = round(sum(float(i["valor"]) for i in items), 2)
        result = {
            "status": "sucesso",
            "quantidade": len(items),
            "total_encontrado": total,
            "lancamentos": items,
        }
        self.db.log_action(
            "buscar_lancamentos",
            {
                "categoria": cat,
                "texto": texto.strip(),
                "valor_min": valor_min,
                "valor_max": valor_max,
            },
            {"quantidade": len(items), "total_encontrado": total},
        )
        return result

    def remover_despesa(self, despesa_id: str) -> dict[str, Any]:
        """Remove uma despesa registrada incorretamente pelo seu ID (ex.: 'exp_a1b2c3d4' ou '3').

        Args:
            despesa_id: ID da despesa a ser removida.
        """
        deleted = self.db.delete_expense(str(despesa_id))
        if not deleted:
            return {
                "status": "erro",
                "mensagem": f"Nenhuma despesa encontrada com o ID '{despesa_id}'.",
            }
        result = {"status": "sucesso", "despesa_removida": deleted}
        self.db.log_action(
            "remover_despesa",
            {"despesa_id": str(despesa_id)},
            {"removida": deleted["id"]},
        )
        return result

    def criar_lembrete_pagamento(
        self,
        titulo: str,
        valor: float,
        data_vencimento: str,
        categoria: str = "moradia",
    ) -> dict[str, Any]:
        """Cria um lembrete de conta a pagar no Firebase e gera um arquivo de calendário .ics real.

        Args:
            titulo: Nome da conta ou compromisso (ex.: "Fatura Cartão Nubank", "Boleto Internet").
            valor: Valor previsto em reais.
            data_vencimento: Data de vencimento no formato YYYY-MM-DD.
            categoria: Categoria relacionada ao pagamento.
        """
        if not titulo or not titulo.strip():
            return {"status": "erro", "mensagem": "O título do lembrete é obrigatório."}
        if valor <= 0:
            return {"status": "erro", "mensagem": "O valor do lembrete deve ser maior que zero."}

        try:
            iso_due = _parse_iso_date(data_vencimento)
        except ValueError as exc:
            return {"status": "erro", "mensagem": str(exc)}

        cat = _normalize_category(categoria)
        due_date = date.fromisoformat(iso_due)
        next_day = due_date + timedelta(days=1)
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        slug = _slugify(titulo)
        filename = f"lembrete_{iso_due}_{slug}.ics"
        ics_path = self.outputs_dir / filename

        summary = f"Pagar: {titulo.strip()} ({_format_brl(valor)})"
        description = (
            f"Lembrete gerado pelo FinGuard AI.\\n"
            f"Conta: {titulo.strip()}\\n"
            f"Valor: {_format_brl(valor)}\\n"
            f"Categoria: {cat}"
        )

        ics_content = "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//FinGuard AI Agent//PT-BR",
                "CALSCALE:GREGORIAN",
                "BEGIN:VEVENT",
                f"UID:finguard-{timestamp}-{slug}@local",
                f"DTSTAMP:{timestamp}Z",
                f"DTSTART;VALUE=DATE:{due_date.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{next_day.strftime('%Y%m%d')}",
                f"SUMMARY:{summary}",
                f"DESCRIPTION:{description}",
                "BEGIN:VALARM",
                "TRIGGER:-P1D",
                "ACTION:DISPLAY",
                f"DESCRIPTION:Vence amanhã: {summary}",
                "END:VALARM",
                "END:VEVENT",
                "END:VCALENDAR",
                "",
            ]
        )
        ics_path.write_text(ics_content, encoding="utf-8")

        reminder = self.db.add_reminder(
            titulo=titulo.strip(),
            valor=float(valor),
            data_vencimento=iso_due,
            categoria=cat,
            arquivo_ics=filename,
        )

        result = {
            "status": "sucesso",
            "lembrete": reminder,
            "arquivo_gerado": filename,
            "caminho_arquivo": str(ics_path),
        }
        self.db.log_action(
            "criar_lembrete_pagamento",
            {
                "titulo": titulo.strip(),
                "valor": valor,
                "data_vencimento": iso_due,
                "categoria": cat,
            },
            {"lembrete_id": reminder["id"], "arquivo_gerado": filename},
        )
        return result

    def exportar_relatorio_mensal(
        self,
        mes: int = 0,
        ano: int = 0,
        formato: str = "ambos",
    ) -> dict[str, Any]:
        """Exporta as despesas e o balanço do mês em arquivos reais (CSV pronto para Excel e/ou relatório Markdown).

        Args:
            mes: Número do mês (1 a 12). Use 0 para o mês atual.
            ano: Ano com 4 dígitos. Use 0 para o ano atual.
            formato: Formato de saída: 'csv', 'markdown' ou 'ambos'.
        """
        today = date.today()
        target_month = mes if 1 <= mes <= 12 else today.month
        target_year = ano if ano >= 2000 else today.year
        fmt = _normalize_text(formato)
        if fmt not in ("csv", "markdown", "ambos"):
            fmt = "ambos"

        resumo = self.consultar_resumo_mensal(target_month, target_year)
        expenses = self.db.get_expenses_for_month(target_year, target_month)
        periodo = f"{target_year:04d}-{target_month:02d}"
        arquivos_gerados: list[dict[str, str]] = []

        if fmt in ("csv", "ambos"):
            csv_name = f"relatorio_despesas_{periodo}.csv"
            csv_path = self.outputs_dir / csv_name
            with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f, delimiter=";")
                writer.writerow(
                    ["ID", "Data", "Descricao", "Categoria", "Forma de Pagamento", "Valor (R$)"]
                )
                for exp in expenses:
                    writer.writerow(
                        [
                            exp["id"],
                            exp["data"],
                            exp["descricao"],
                            exp["categoria"],
                            exp["forma_pagamento"],
                            f"{float(exp['valor']):.2f}".replace(".", ","),
                        ]
                    )
            arquivos_gerados.append({"tipo": "csv", "arquivo": csv_name, "caminho": str(csv_path)})

        if fmt in ("markdown", "ambos"):
            md_name = f"resumo_executivo_{periodo}.md"
            md_path = self.outputs_dir / md_name
            lines = [
                f"# Relatório Financeiro — {periodo}",
                "",
                f"- **Gerado em:** {datetime.now().strftime('%d/%m/%Y %H:%M')}",
                f"- **Total gasto no mês:** {_format_brl(resumo['total_gasto'])}",
                f"- **Quantidade de lançamentos:** {resumo['quantidade_despesas']}",
                "",
                "## Gastos por Categoria",
                "",
                "| Categoria | Lançamentos | Total | Participação | Limite Mensal | Status |",
                "|---|---:|---:|---:|---:|---|",
            ]
            for cat in resumo["por_categoria"]:
                limite_str = (
                    _format_brl(cat["limite_mensal"])
                    if cat["limite_mensal"] is not None
                    else "Sem limite"
                )
                lines.append(
                    f"| {cat['categoria']} | {cat['quantidade']} | {_format_brl(cat['total'])} "
                    f"| {cat['participacao_pct']}% | {limite_str} | {cat['status_orcamento']} |"
                )

            if resumo["alertas"]:
                lines.extend(["", "## Alertas de Orçamento", ""])
                for alerta in resumo["alertas"]:
                    lines.append(f"- {alerta}")

            if resumo["lembretes_no_mes"]:
                lines.extend(["", "## Lembretes de Pagamento no Mês", ""])
                for rem in resumo["lembretes_no_mes"]:
                    lines.append(
                        f"- **{rem['data_vencimento']}** — {rem['titulo']}: "
                        f"{_format_brl(rem['valor'])} ({rem['status']})"
                    )

            md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            arquivos_gerados.append(
                {"tipo": "markdown", "arquivo": md_name, "caminho": str(md_path)}
            )

        result = {
            "status": "sucesso",
            "periodo": periodo,
            "total_exportado": resumo["total_gasto"],
            "quantidade_despesas": len(expenses),
            "arquivos_gerados": arquivos_gerados,
        }
        self.db.log_action(
            "exportar_relatorio_mensal",
            {"mes": target_month, "ano": target_year, "formato": fmt},
            {"arquivos_gerados": [a["arquivo"] for a in arquivos_gerados]},
        )
        return result

    def as_callables(self) -> list[Callable[..., Any]]:
        """Retorna a lista de funções Python expostas ao Gemini via Function Calling."""
        return [
            self.registrar_despesa,
            self.definir_limite_categoria,
            self.consultar_resumo_mensal,
            self.buscar_lancamentos,
            self.remover_despesa,
            self.criar_lembrete_pagamento,
            self.exportar_relatorio_mensal,
        ]

    def as_map(self) -> dict[str, Callable[..., Any]]:
        return {fn.__name__: fn for fn in self.as_callables()}

    def seed_demo_data(self) -> dict[str, Any]:
        """Popula um cenário realista do mês atual para demonstrações rápidas."""
        today = date.today()
        y, m = today.year, today.month
        day1 = f"{y:04d}-{m:02d}-02"
        day2 = f"{y:04d}-{m:02d}-04"
        day3 = f"{y:04d}-{m:02d}-05"
        due = f"{y:04d}-{m:02d}-{min(25, max(today.day + 5, 15)):02d}"

        self.definir_limite_categoria("alimentacao", 900.0)
        self.definir_limite_categoria("transporte", 350.0)
        self.definir_limite_categoria("lazer", 300.0)
        self.definir_limite_categoria("assinaturas", 150.0)

        self.registrar_despesa("Supermercado Pão de Açúcar", 485.40, "alimentacao", day1, "credito")
        self.registrar_despesa("Almoço executivo com cliente", 92.00, "alimentacao", day2, "pix")
        self.registrar_despesa("Uber para reunião", 46.80, "transporte", day2, "credito")
        self.registrar_despesa("Spotify + Google One + Notion", 118.90, "assinaturas", day3, "credito")
        self.registrar_despesa("iFood jantar sexta", 148.50, "alimentacao", day3, "pix")
        self.criar_lembrete_pagamento("Internet Fibra 500Mb", 129.90, due, "moradia")

        return self.consultar_resumo_mensal(m, y)
