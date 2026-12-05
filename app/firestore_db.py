from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import httpx

from app.config import FirebaseConfig
from app.storage import (
    action_log_dedup_key,
    build_snapshot,
    expense_dedup_key,
    reminder_dedup_key,
)

COL_EXPENSES = "finguard_despesas"
COL_BUDGETS = "finguard_orcamentos"
COL_REMINDERS = "finguard_lembretes"
COL_ACTION_LOGS = "finguard_log_acoes"


def _to_firestore_value(value: Any) -> dict[str, Any]:
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, dict):
        return {"mapValue": {"fields": {str(k): _to_firestore_value(v) for k, v in value.items()}}}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_to_firestore_value(v) for v in value]}}
    return {"stringValue": str(value)}


def _from_firestore_value(raw: dict[str, Any]) -> Any:
    if "nullValue" in raw:
        return None
    if "booleanValue" in raw:
        return bool(raw["booleanValue"])
    if "integerValue" in raw:
        return int(raw["integerValue"])
    if "doubleValue" in raw:
        return float(raw["doubleValue"])
    if "stringValue" in raw:
        return str(raw["stringValue"])
    if "mapValue" in raw:
        fields = raw["mapValue"].get("fields", {})
        return {k: _from_firestore_value(v) for k, v in fields.items()}
    if "arrayValue" in raw:
        values = raw["arrayValue"].get("values", [])
        return [_from_firestore_value(v) for v in values]
    return None


def _encode_fields(data: dict[str, Any]) -> dict[str, Any]:
    return {"fields": {k: _to_firestore_value(v) for k, v in data.items()}}


def _decode_document(doc: dict[str, Any]) -> dict[str, Any]:
    name = doc.get("name", "")
    doc_id = name.rsplit("/", 1)[-1] if "/" in name else name
    fields = doc.get("fields", {})
    decoded = {k: _from_firestore_value(v) for k, v in fields.items()}
    decoded.setdefault("id", doc_id)
    return decoded


class FirestoreDatabase:
    """Camada de persistência real em Firebase Cloud Firestore via REST API v1."""

    backend_name = "firebase_firestore"

    def __init__(
        self,
        firebase_config: FirebaseConfig,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.firebase_config = firebase_config
        self.project_id = firebase_config.project_id
        self.api_key = firebase_config.api_key
        self.base_url = (
            f"https://firestore.googleapis.com/v1/projects/{self.project_id}"
            "/databases/(default)/documents"
        )
        self._client = http_client or httpx.Client(timeout=timeout)

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def _params(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"key": self.api_key}
        if extra:
            params.update(extra)
        return params

    def _list_collection(self, collection: str) -> list[dict[str, Any]]:
        docs: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            extra: dict[str, Any] = {"pageSize": 300}
            if page_token:
                extra["pageToken"] = page_token
            resp = self._client.get(self._url(collection), params=self._params(extra))
            resp.raise_for_status()
            payload = resp.json()
            for raw_doc in payload.get("documents", []):
                docs.append(_decode_document(raw_doc))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return docs

    def _get_doc(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        resp = self._client.get(self._url(f"{collection}/{doc_id}"), params=self._params())
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return _decode_document(resp.json())

    def _put_doc(self, collection: str, doc_id: str, data: dict[str, Any]) -> dict[str, Any]:
        resp = self._client.patch(
            self._url(f"{collection}/{doc_id}"),
            params=self._params(),
            json=_encode_fields(data),
        )
        resp.raise_for_status()
        return _decode_document(resp.json())

    def _delete_doc(self, collection: str, doc_id: str) -> None:
        resp = self._client.delete(
            self._url(f"{collection}/{doc_id}"),
            params=self._params(),
        )
        if resp.status_code != 404:
            resp.raise_for_status()

    def ping(self) -> bool:
        resp = self._client.get(
            self._url(COL_EXPENSES),
            params=self._params({"pageSize": 1}),
        )
        return resp.status_code == 200

    def add_expense(
        self,
        *,
        descricao: str,
        valor: float,
        categoria: str,
        data: str,
        forma_pagamento: str,
    ) -> dict[str, Any]:
        doc_id = f"exp_{uuid.uuid4().hex[:8]}"
        criado_em = datetime.now().isoformat(timespec="seconds")
        record = {
            "id": doc_id,
            "descricao": descricao,
            "valor": round(float(valor), 2),
            "categoria": categoria,
            "data": data,
            "forma_pagamento": forma_pagamento,
            "criado_em": criado_em,
        }
        return self._put_doc(COL_EXPENSES, doc_id, record)

    def delete_expense(self, despesa_id: str | int) -> dict[str, Any] | None:
        clean_id = str(despesa_id).strip().lstrip("#")
        existing = self._get_doc(COL_EXPENSES, clean_id)
        if not existing:
            return None
        self._delete_doc(COL_EXPENSES, clean_id)
        return existing

    def set_budget(self, categoria: str, limite_mensal: float) -> dict[str, Any]:
        atualizado_em = datetime.now().isoformat(timespec="seconds")
        record = {
            "categoria": categoria,
            "limite_mensal": round(float(limite_mensal), 2),
            "atualizado_em": atualizado_em,
        }
        return self._put_doc(COL_BUDGETS, categoria, record)

    def get_budget(self, categoria: str) -> dict[str, Any] | None:
        return self._get_doc(COL_BUDGETS, categoria)

    def list_budgets(self) -> list[dict[str, Any]]:
        items = self._list_collection(COL_BUDGETS)
        return sorted(items, key=lambda x: str(x.get("categoria", "")))

    def get_expenses_for_month(self, year: int, month: int) -> list[dict[str, Any]]:
        prefix = f"{year:04d}-{month:02d}-"
        all_items = self._list_collection(COL_EXPENSES)
        filtered = [e for e in all_items if str(e.get("data", "")).startswith(prefix)]
        return sorted(
            filtered,
            key=lambda x: (str(x.get("data", "")), str(x.get("criado_em", ""))),
            reverse=True,
        )

    def get_category_month_total(self, categoria: str, year: int, month: int) -> float:
        expenses = self.get_expenses_for_month(year, month)
        total = sum(float(e["valor"]) for e in expenses if e.get("categoria") == categoria)
        return round(total, 2)

    def search_expenses(
        self,
        *,
        categoria: str = "",
        texto: str = "",
        valor_min: float = 0.0,
        valor_max: float = 0.0,
        limite: int = 20,
    ) -> list[dict[str, Any]]:
        items = self._list_collection(COL_EXPENSES)
        results: list[dict[str, Any]] = []
        text_lower = texto.lower()
        for item in items:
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
        return results[: max(1, min(limite, 100))]

    def add_reminder(
        self,
        *,
        titulo: str,
        valor: float,
        data_vencimento: str,
        categoria: str,
        arquivo_ics: str,
    ) -> dict[str, Any]:
        doc_id = f"rem_{uuid.uuid4().hex[:8]}"
        criado_em = datetime.now().isoformat(timespec="seconds")
        record = {
            "id": doc_id,
            "titulo": titulo,
            "valor": round(float(valor), 2),
            "data_vencimento": data_vencimento,
            "categoria": categoria,
            "status": "pendente",
            "arquivo_ics": arquivo_ics,
            "criado_em": criado_em,
        }
        return self._put_doc(COL_REMINDERS, doc_id, record)

    def list_reminders(
        self, year: int | None = None, month: int | None = None
    ) -> list[dict[str, Any]]:
        items = self._list_collection(COL_REMINDERS)
        if year and month:
            prefix = f"{year:04d}-{month:02d}-"
            items = [r for r in items if str(r.get("data_vencimento", "")).startswith(prefix)]
        return sorted(items, key=lambda x: str(x.get("data_vencimento", "")))

    def log_action(
        self, ferramenta: str, argumentos: dict[str, Any], resultado: dict[str, Any]
    ) -> None:
        doc_id = f"log_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"
        criado_em = datetime.now().isoformat(timespec="seconds")
        record = {
            "id": doc_id,
            "ferramenta": ferramenta,
            "argumentos": argumentos,
            "resultado": resultado,
            "criado_em": criado_em,
        }
        self._put_doc(COL_ACTION_LOGS, doc_id, record)

    def list_action_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        items = self._list_collection(COL_ACTION_LOGS)
        items.sort(key=lambda x: str(x.get("criado_em", "")), reverse=True)
        return items[:limit]

    def list_all_expenses(self) -> list[dict[str, Any]]:
        all_items = self._list_collection(COL_EXPENSES)
        return sorted(
            all_items,
            key=lambda x: (str(x.get("data", "")), str(x.get("criado_em", ""))),
            reverse=True,
        )

    def reset_all(self) -> None:
        for col in (COL_EXPENSES, COL_BUDGETS, COL_REMINDERS, COL_ACTION_LOGS):
            docs = self._list_collection(col)
            for doc in docs:
                doc_id = str(doc.get("id") or doc.get("categoria") or "")
                if doc_id:
                    self._delete_doc(col, doc_id)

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

        existing_exp_keys = {expense_dedup_key(e) for e in self.list_all_expenses()}
        existing_rem_keys = {reminder_dedup_key(r) for r in self.list_reminders()}
        existing_log_keys = {action_log_dedup_key(a) for a in self.list_action_logs(limit=200)}
        counts = {"despesas": 0, "orcamentos": 0, "lembretes": 0, "log_acoes": 0}

        for raw in snapshot.get("despesas", []) or []:
            try:
                desc = str(raw["descricao"]).strip()
                val = round(float(raw["valor"]), 2)
                if not desc or val <= 0:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            cat = str(raw.get("categoria") or "outros")
            dt = str(raw.get("data") or datetime.now().date().isoformat())
            pay = str(raw.get("forma_pagamento") or "pix")
            criado_em = str(
                raw.get("criado_em") or datetime.now().isoformat(timespec="seconds")
            )
            record = {
                "id": f"exp_{uuid.uuid4().hex[:8]}",
                "descricao": desc,
                "valor": val,
                "categoria": cat,
                "data": dt,
                "forma_pagamento": pay,
                "criado_em": criado_em,
            }
            key = expense_dedup_key(record)
            if key in existing_exp_keys:
                continue
            self._put_doc(COL_EXPENSES, record["id"], record)
            existing_exp_keys.add(key)
            counts["despesas"] += 1

        for raw in snapshot.get("orcamentos", []) or []:
            try:
                cat = str(raw["categoria"]).strip()
                limite = round(float(raw["limite_mensal"]), 2)
                if not cat or limite <= 0:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            record = {
                "categoria": cat,
                "limite_mensal": limite,
                "atualizado_em": str(
                    raw.get("atualizado_em") or datetime.now().isoformat(timespec="seconds")
                ),
            }
            self._put_doc(COL_BUDGETS, cat, record)
            counts["orcamentos"] += 1

        for raw in snapshot.get("lembretes", []) or []:
            try:
                titulo = str(raw["titulo"]).strip()
                val = round(float(raw["valor"]), 2)
                venc = str(raw["data_vencimento"]).strip()
                if not titulo or val <= 0 or not venc:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            record = {
                "id": f"rem_{uuid.uuid4().hex[:8]}",
                "titulo": titulo,
                "valor": val,
                "data_vencimento": venc,
                "categoria": str(raw.get("categoria") or "moradia"),
                "status": str(raw.get("status") or "pendente"),
                "arquivo_ics": str(raw.get("arquivo_ics") or ""),
                "criado_em": str(
                    raw.get("criado_em") or datetime.now().isoformat(timespec="seconds")
                ),
            }
            key = reminder_dedup_key(record)
            if key in existing_rem_keys:
                continue
            self._put_doc(COL_REMINDERS, record["id"], record)
            existing_rem_keys.add(key)
            counts["lembretes"] += 1

        for raw in snapshot.get("log_acoes", []) or []:
            ferramenta = str(raw.get("ferramenta") or "").strip()
            criado_em = str(raw.get("criado_em") or "").strip()
            if not ferramenta or not criado_em:
                continue
            key = (ferramenta, criado_em)
            if key in existing_log_keys:
                continue
            doc_id = f"log_{uuid.uuid4().hex[:8]}"
            record = {
                "id": doc_id,
                "ferramenta": ferramenta,
                "argumentos": raw.get("argumentos") if isinstance(raw.get("argumentos"), dict) else {},
                "resultado": raw.get("resultado") if isinstance(raw.get("resultado"), dict) else {},
                "criado_em": criado_em,
            }
            self._put_doc(COL_ACTION_LOGS, doc_id, record)
            existing_log_keys.add(key)
            counts["log_acoes"] += 1

        return counts
