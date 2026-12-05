from __future__ import annotations

import copy
import csv
import io
import json
import re
import unicodedata
import uuid
from datetime import datetime
from typing import Any

from app.config import Settings

STORAGE_MODES = ("sqlite", "firestore", "browser")

STORAGE_MODE_INFO: list[dict[str, str]] = [
    {
        "id": "sqlite",
        "short": "Padrão",
        "label": "Padrão (SQLite)",
        "description": "Salva no banco SQLite local do aplicativo.",
    },
    {
        "id": "firestore",
        "short": "Nuvem",
        "label": "Nuvem (Firebase)",
        "description": "Salva no Cloud Firestore sincronizado em tempo real.",
    },
    {
        "id": "browser",
        "short": "Navegador",
        "label": "Local (Navegador)",
        "description": "Salva diretamente no localStorage do seu navegador.",
    },
]


def normalize_storage_mode(mode: str | None) -> str:
    value = (mode or "").strip().lower()
    if value in ("sqlite", "padrao", "default", "local_db"):
        return "sqlite"
    if value in ("firestore", "firebase", "firebase_firestore", "nuvem", "cloud"):
        return "firestore"
    if value in ("browser", "browser_local", "navegador", "localstorage"):
        return "browser"
    return "sqlite"


def expense_dedup_key(item: dict[str, Any]) -> tuple[str, float, str, str, str]:
    return (
        str(item.get("descricao", "")).strip().lower(),
        round(float(item.get("valor", 0.0)), 2),
        str(item.get("categoria", "outros")).strip().lower(),
        str(item.get("data", "")).strip(),
        str(item.get("forma_pagamento", "pix")).strip().lower(),
    )


def reminder_dedup_key(item: dict[str, Any]) -> tuple[str, float, str, str]:
    return (
        str(item.get("titulo", "")).strip().lower(),
        round(float(item.get("valor", 0.0)), 2),
        str(item.get("data_vencimento", "")).strip(),
        str(item.get("categoria", "moradia")).strip().lower(),
    )


def action_log_dedup_key(item: dict[str, Any]) -> tuple[str, str]:
    return (
        str(item.get("ferramenta", "")).strip(),
        str(item.get("criado_em", "")).strip(),
    )


def build_snapshot(
    *,
    source_backend: str,
    despesas: list[dict[str, Any]],
    orcamentos: list[dict[str, Any]],
    lembretes: list[dict[str, Any]],
    log_acoes: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "source_backend": source_backend,
        "despesas": copy.deepcopy(despesas),
        "orcamentos": copy.deepcopy(orcamentos),
        "lembretes": copy.deepcopy(lembretes),
        "log_acoes": copy.deepcopy(log_acoes),
    }


class MemoryDatabase:
    """Repositório em memória hidratado a partir do localStorage do navegador."""

    def __init__(self, *, backend_name: str = "browser_local") -> None:
        self.backend_name = backend_name
        self._expenses: list[dict[str, Any]] = []
        self._budgets: dict[str, dict[str, Any]] = {}
        self._reminders: list[dict[str, Any]] = []
        self._action_logs: list[dict[str, Any]] = []

    @classmethod
    def from_snapshot(
        cls,
        snapshot: dict[str, Any] | None,
        *,
        backend_name: str = "browser_local",
    ) -> "MemoryDatabase":
        repo = cls(backend_name=backend_name)
        if snapshot and isinstance(snapshot, dict):
            repo.import_snapshot(snapshot, replace=True)
        return repo

    def ping(self) -> bool:
        return True

    def add_expense(
        self,
        *,
        descricao: str,
        valor: float,
        categoria: str,
        data: str,
        forma_pagamento: str,
    ) -> dict[str, Any]:
        record = {
            "id": f"exp_{uuid.uuid4().hex[:8]}",
            "descricao": descricao,
            "valor": round(float(valor), 2),
            "categoria": categoria,
            "data": data,
            "forma_pagamento": forma_pagamento,
            "criado_em": datetime.now().isoformat(timespec="seconds"),
        }
        self._expenses.append(record)
        return copy.deepcopy(record)

    def delete_expense(self, despesa_id: str | int) -> dict[str, Any] | None:
        clean = str(despesa_id).strip().lstrip("#")
        for idx, item in enumerate(self._expenses):
            if str(item.get("id", "")) == clean:
                return copy.deepcopy(self._expenses.pop(idx))
        return None

    def set_budget(self, categoria: str, limite_mensal: float) -> dict[str, Any]:
        record = {
            "categoria": categoria,
            "limite_mensal": round(float(limite_mensal), 2),
            "atualizado_em": datetime.now().isoformat(timespec="seconds"),
        }
        self._budgets[categoria] = record
        return copy.deepcopy(record)

    def get_budget(self, categoria: str) -> dict[str, Any] | None:
        row = self._budgets.get(categoria)
        return copy.deepcopy(row) if row else None

    def list_budgets(self) -> list[dict[str, Any]]:
        return [
            copy.deepcopy(v)
            for _, v in sorted(self._budgets.items(), key=lambda kv: kv[0])
        ]

    def list_all_expenses(self) -> list[dict[str, Any]]:
        items = sorted(
            self._expenses,
            key=lambda x: (str(x.get("data", "")), str(x.get("criado_em", ""))),
            reverse=True,
        )
        return copy.deepcopy(items)

    def get_expenses_for_month(self, year: int, month: int) -> list[dict[str, Any]]:
        prefix = f"{year:04d}-{month:02d}-"
        filtered = [e for e in self._expenses if str(e.get("data", "")).startswith(prefix)]
        filtered.sort(
            key=lambda x: (str(x.get("data", "")), str(x.get("criado_em", ""))),
            reverse=True,
        )
        return copy.deepcopy(filtered)

    def get_category_month_total(self, categoria: str, year: int, month: int) -> float:
        expenses = self.get_expenses_for_month(year, month)
        return round(
            sum(float(e["valor"]) for e in expenses if e.get("categoria") == categoria),
            2,
        )

    def search_expenses(
        self,
        *,
        categoria: str = "",
        texto: str = "",
        valor_min: float = 0.0,
        valor_max: float = 0.0,
        limite: int = 20,
    ) -> list[dict[str, Any]]:
        text_lower = texto.lower()
        results: list[dict[str, Any]] = []
        for item in self._expenses:
            if categoria and item.get("categoria") != categoria:
                continue
            if text_lower and text_lower not in str(item.get("descricao", "")).lower():
                continue
            val = float(item.get("valor", 0.0))
            if valor_min > 0 and val < valor_min:
                continue
            if valor_max > 0 and val > valor_max:
                continue
            results.append(item)

        results.sort(
            key=lambda x: (str(x.get("data", "")), str(x.get("criado_em", ""))),
            reverse=True,
        )
        return copy.deepcopy(results[: max(1, min(limite, 100))])

    def add_reminder(
        self,
        *,
        titulo: str,
        valor: float,
        data_vencimento: str,
        categoria: str,
        arquivo_ics: str,
    ) -> dict[str, Any]:
        record = {
            "id": f"rem_{uuid.uuid4().hex[:8]}",
            "titulo": titulo,
            "valor": round(float(valor), 2),
            "data_vencimento": data_vencimento,
            "categoria": categoria,
            "status": "pendente",
            "arquivo_ics": arquivo_ics,
            "criado_em": datetime.now().isoformat(timespec="seconds"),
        }
        self._reminders.append(record)
        return copy.deepcopy(record)

    def list_reminders(
        self, year: int | None = None, month: int | None = None
    ) -> list[dict[str, Any]]:
        items = self._reminders
        if year and month:
            prefix = f"{year:04d}-{month:02d}-"
            items = [r for r in items if str(r.get("data_vencimento", "")).startswith(prefix)]
        return copy.deepcopy(
            sorted(items, key=lambda x: str(x.get("data_vencimento", "")))
        )

    def log_action(
        self, ferramenta: str, argumentos: dict[str, Any], resultado: dict[str, Any]
    ) -> None:
        self._action_logs.append(
            {
                "id": f"log_{uuid.uuid4().hex[:8]}",
                "ferramenta": ferramenta,
                "argumentos": copy.deepcopy(argumentos),
                "resultado": copy.deepcopy(resultado),
                "criado_em": datetime.now().isoformat(timespec="seconds"),
            }
        )

    def list_action_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        ordered = sorted(
            self._action_logs,
            key=lambda x: str(x.get("criado_em", "")),
            reverse=True,
        )
        return copy.deepcopy(ordered[:limit])

    def reset_all(self) -> None:
        self._expenses.clear()
        self._budgets.clear()
        self._reminders.clear()
        self._action_logs.clear()

    def export_snapshot(self) -> dict[str, Any]:
        return build_snapshot(
            source_backend=self.backend_name,
            despesas=self.list_all_expenses(),
            orcamentos=self.list_budgets(),
            lembretes=self.list_reminders(),
            log_acoes=self.list_action_logs(limit=200),
        )

    def import_snapshot(
        self, snapshot: dict[str, Any], *, replace: bool = False
    ) -> dict[str, int]:
        if replace:
            self.reset_all()

        existing_exp_keys = {expense_dedup_key(e) for e in self._expenses}
        existing_exp_ids = {str(e.get("id", "")) for e in self._expenses if e.get("id")}
        existing_rem_keys = {reminder_dedup_key(r) for r in self._reminders}
        existing_log_keys = {action_log_dedup_key(a) for a in self._action_logs}

        counts = {"despesas": 0, "orcamentos": 0, "lembretes": 0, "log_acoes": 0}

        for raw in snapshot.get("despesas", []) or []:
            try:
                valor = round(float(raw["valor"]), 2)
                descricao = str(raw["descricao"]).strip()
                if not descricao or valor <= 0:
                    continue
            except (KeyError, TypeError, ValueError):
                continue

            item = {
                "id": str(raw.get("id") or f"exp_{uuid.uuid4().hex[:8]}"),
                "descricao": descricao,
                "valor": valor,
                "categoria": str(raw.get("categoria") or "outros"),
                "data": str(raw.get("data") or datetime.now().date().isoformat()),
                "forma_pagamento": str(raw.get("forma_pagamento") or "pix"),
                "criado_em": str(
                    raw.get("criado_em") or datetime.now().isoformat(timespec="seconds")
                ),
            }
            key = expense_dedup_key(item)
            if key in existing_exp_keys:
                continue
            if item["id"] in existing_exp_ids:
                item["id"] = f"exp_{uuid.uuid4().hex[:8]}"
            self._expenses.append(item)
            existing_exp_keys.add(key)
            existing_exp_ids.add(item["id"])
            counts["despesas"] += 1

        for raw in snapshot.get("orcamentos", []) or []:
            try:
                cat = str(raw["categoria"]).strip()
                limite = round(float(raw["limite_mensal"]), 2)
                if not cat or limite <= 0:
                    continue
            except (KeyError, TypeError, ValueError):
                continue

            self._budgets[cat] = {
                "categoria": cat,
                "limite_mensal": limite,
                "atualizado_em": str(
                    raw.get("atualizado_em") or datetime.now().isoformat(timespec="seconds")
                ),
            }
            counts["orcamentos"] += 1

        for raw in snapshot.get("lembretes", []) or []:
            try:
                titulo = str(raw["titulo"]).strip()
                valor = round(float(raw["valor"]), 2)
                venc = str(raw["data_vencimento"]).strip()
                if not titulo or valor <= 0 or not venc:
                    continue
            except (KeyError, TypeError, ValueError):
                continue

            item = {
                "id": str(raw.get("id") or f"rem_{uuid.uuid4().hex[:8]}"),
                "titulo": titulo,
                "valor": valor,
                "data_vencimento": venc,
                "categoria": str(raw.get("categoria") or "moradia"),
                "status": str(raw.get("status") or "pendente"),
                "arquivo_ics": str(raw.get("arquivo_ics") or ""),
                "criado_em": str(
                    raw.get("criado_em") or datetime.now().isoformat(timespec="seconds")
                ),
            }
            key = reminder_dedup_key(item)
            if key in existing_rem_keys:
                continue
            self._reminders.append(item)
            existing_rem_keys.add(key)
            counts["lembretes"] += 1

        for raw in snapshot.get("log_acoes", []) or []:
            ferramenta = str(raw.get("ferramenta") or "").strip()
            criado_em = str(raw.get("criado_em") or "").strip()
            if not ferramenta or not criado_em:
                continue
            item = {
                "id": str(raw.get("id") or f"log_{uuid.uuid4().hex[:8]}"),
                "ferramenta": ferramenta,
                "argumentos": raw.get("argumentos") if isinstance(raw.get("argumentos"), dict) else {},
                "resultado": raw.get("resultado") if isinstance(raw.get("resultado"), dict) else {},
                "criado_em": criado_em,
            }
            key = action_log_dedup_key(item)
            if key in existing_log_keys:
                continue
            self._action_logs.append(item)
            existing_log_keys.add(key)
            counts["log_acoes"] += 1

        return counts


def _strip_accents_lower(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text.strip().lower())
    without = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "_", without).strip("_")


def _parse_amount(raw: str) -> float:
    cleaned = raw.strip().replace("R$", "").replace(" ", "")
    if not cleaned:
        raise ValueError("Valor vazio.")
    if "," in cleaned and "." in cleaned:
        # Ex.: 1.234,50 -> 1234.50 | 1,234.50 -> 1234.50
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    value = round(float(cleaned), 2)
    if value <= 0:
        raise ValueError("Valor deve ser positivo.")
    return value


def export_snapshot_to_csv(snapshot: dict[str, Any]) -> str:
    """Serializa as despesas do snapshot em CSV compatível com Excel PT-BR (UTF-8 BOM + ';')."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    writer.writerow(
        ["ID", "Data", "Descricao", "Categoria", "Forma de Pagamento", "Valor (R$)"]
    )
    for exp in snapshot.get("despesas", []) or []:
        writer.writerow(
            [
                exp.get("id", ""),
                exp.get("data", ""),
                exp.get("descricao", ""),
                exp.get("categoria", "outros"),
                exp.get("forma_pagamento", "pix"),
                f"{float(exp.get('valor', 0.0)):.2f}".replace(".", ","),
            ]
        )
    return "\ufeff" + buf.getvalue()


def parse_json_to_snapshot(json_text: str) -> dict[str, Any]:
    """Valida e converte texto JSON de backup para o formato canônico de snapshot."""
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Arquivo JSON inválido: {exc}") from exc

    if not isinstance(payload, dict):
        raise ValueError("O JSON importado deve ser um objeto com os dados do FinGuard.")

    if not any(k in payload for k in ("despesas", "orcamentos", "lembretes")):
        raise ValueError(
            "JSON sem estrutura reconhecida. Esperado ao menos 'despesas', 'orcamentos' ou 'lembretes'."
        )

    for key in ("despesas", "orcamentos", "lembretes", "log_acoes"):
        if key in payload and payload[key] is not None and not isinstance(payload[key], list):
            raise ValueError(f"O campo '{key}' do JSON precisa ser uma lista.")

    return {
        "schema_version": int(payload.get("schema_version") or 1),
        "despesas": payload.get("despesas") or [],
        "orcamentos": payload.get("orcamentos") or [],
        "lembretes": payload.get("lembretes") or [],
        "log_acoes": payload.get("log_acoes") or [],
    }


def parse_csv_to_snapshot(csv_text: str) -> dict[str, Any]:
    """Converte CSV exportado (ou planilha similar) para o formato canônico de snapshot."""
    from app.tools import _normalize_category, _normalize_payment, _parse_iso_date

    cleaned = csv_text.lstrip("\ufeff").strip()
    if not cleaned:
        raise ValueError("O arquivo CSV está vazio.")

    first_line = cleaned.splitlines()[0]
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","

    reader = csv.DictReader(io.StringIO(cleaned), delimiter=delimiter)
    if not reader.fieldnames:
        raise ValueError("Cabeçalho CSV não encontrado.")

    normalized_fields = {_strip_accents_lower(name): name for name in reader.fieldnames if name}

    def _pick(row: dict[str, str], candidates: tuple[str, ...]) -> str:
        for cand in candidates:
            orig = normalized_fields.get(cand)
            if orig and row.get(orig) is not None:
                return str(row[orig]).strip()
        return ""

    despesas: list[dict[str, Any]] = []
    for row in reader:
        desc = _pick(row, ("descricao", "description", "titulo", "item"))
        raw_val = _pick(row, ("valor_r", "valor", "value", "amount", "preco"))
        if not desc or not raw_val:
            continue
        try:
            valor = _parse_amount(raw_val)
            iso_date = _parse_iso_date(_pick(row, ("data", "date")))
        except ValueError:
            continue

        cat = _normalize_category(_pick(row, ("categoria", "category")) or "outros")
        pay = _normalize_payment(
            _pick(row, ("forma_de_pagamento", "forma_pagamento", "pagamento", "payment")) or "pix"
        )
        raw_id = _pick(row, ("id",))

        despesas.append(
            {
                "id": raw_id or f"exp_{uuid.uuid4().hex[:8]}",
                "descricao": desc,
                "valor": valor,
                "categoria": cat,
                "data": iso_date,
                "forma_pagamento": pay,
                "criado_em": datetime.now().isoformat(timespec="seconds"),
            }
        )

    if not despesas:
        raise ValueError(
            "Nenhuma despesa válida encontrada no CSV. Verifique colunas como Descricao, Valor e Data."
        )

    return {
        "schema_version": 1,
        "despesas": despesas,
        "orcamentos": [],
        "lembretes": [],
        "log_acoes": [],
    }


class StorageManager:
    """Gerencia os 3 modos de armazenamento (Padrão SQLite, Nuvem Firebase e Local Navegador) com migração."""

    def __init__(
        self,
        settings: Settings,
        *,
        sqlite_repo: Any | None = None,
        firestore_repo: Any | None = None,
        default_mode: str | None = None,
    ) -> None:
        from app.database import FinanceDatabase

        self.settings = settings
        self.sqlite_repo = sqlite_repo or FinanceDatabase(settings.db_path)
        self._firestore_repo = firestore_repo

        resolved = normalize_storage_mode(default_mode or settings.storage_backend)
        self.active_mode: str = resolved if resolved in STORAGE_MODES else "sqlite"

    def _get_firestore_repo(self) -> Any:
        if self._firestore_repo is None:
            from app.firestore_db import FirestoreDatabase

            self._firestore_repo = FirestoreDatabase(self.settings.firebase)
        return self._firestore_repo

    def get_repo(
        self,
        mode: str | None = None,
        browser_state: dict[str, Any] | None = None,
    ) -> Any:
        target = normalize_storage_mode(mode or self.active_mode)
        if target == "firestore":
            return self._get_firestore_repo()
        if target == "browser":
            return MemoryDatabase.from_snapshot(browser_state, backend_name="browser_local")
        return self.sqlite_repo

    def switch_mode(
        self,
        from_mode: str,
        to_mode: str,
        *,
        migrate: bool = True,
        browser_state: dict[str, Any] | None = None,
        target_browser_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        src_mode = normalize_storage_mode(from_mode)
        dst_mode = normalize_storage_mode(to_mode)

        src_repo = self.get_repo(src_mode, browser_state=browser_state)
        src_snapshot = src_repo.export_snapshot()

        if dst_mode == "browser":
            initial_browser = browser_state if src_mode == "browser" else target_browser_state
            dst_repo = MemoryDatabase.from_snapshot(
                initial_browser, backend_name="browser_local"
            )
        else:
            dst_repo = self.get_repo(dst_mode)

        migrated = {"despesas": 0, "orcamentos": 0, "lembretes": 0, "log_acoes": 0}
        if migrate and src_mode != dst_mode:
            migrated = dst_repo.import_snapshot(src_snapshot, replace=False)

        self.active_mode = dst_mode

        return {
            "from_mode": src_mode,
            "to_mode": dst_mode,
            "migrated": migrated,
            "target_repo": dst_repo,
            "browser_state": dst_repo.export_snapshot() if dst_mode == "browser" else None,
        }
