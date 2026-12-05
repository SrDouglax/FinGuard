from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from app.config import Settings
from app.firestore_db import FirestoreDatabase
from app.storage import (
    action_log_dedup_key,
    build_snapshot,
    expense_dedup_key,
    reminder_dedup_key,
)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS despesas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    descricao TEXT NOT NULL,
    valor REAL NOT NULL CHECK(valor > 0),
    categoria TEXT NOT NULL,
    data TEXT NOT NULL,
    forma_pagamento TEXT NOT NULL,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orcamentos (
    categoria TEXT PRIMARY KEY,
    limite_mensal REAL NOT NULL CHECK(limite_mensal > 0),
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lembretes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    titulo TEXT NOT NULL,
    valor REAL NOT NULL CHECK(valor > 0),
    data_vencimento TEXT NOT NULL,
    categoria TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pendente',
    arquivo_ics TEXT,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS log_acoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ferramenta TEXT NOT NULL,
    argumentos TEXT NOT NULL,
    resultado TEXT NOT NULL,
    criado_em TEXT NOT NULL
);
"""


class FinanceDatabase:
    """Camada de persistência local SQLite (usada em testes offline ou fallback)."""

    backend_name = "sqlite"

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def add_expense(
        self,
        *,
        descricao: str,
        valor: float,
        categoria: str,
        data: str,
        forma_pagamento: str,
    ) -> dict[str, Any]:
        criado_em = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO despesas (descricao, valor, categoria, data, forma_pagamento, criado_em)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (descricao, round(valor, 2), categoria, data, forma_pagamento, criado_em),
            )
            expense_id = int(cursor.lastrowid)
            row = conn.execute(
                "SELECT * FROM despesas WHERE id = ?", (expense_id,)
            ).fetchone()
        item = dict(row)
        item["id"] = str(item["id"])
        return item

    def delete_expense(self, despesa_id: str | int) -> dict[str, Any] | None:
        clean = str(despesa_id).strip().lstrip("#")
        if not clean.isdigit():
            return None
        numeric_id = int(clean)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM despesas WHERE id = ?", (numeric_id,)
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM despesas WHERE id = ?", (numeric_id,))
        item = dict(row)
        item["id"] = str(item["id"])
        return item

    def set_budget(self, categoria: str, limite_mensal: float) -> dict[str, Any]:
        atualizado_em = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO orcamentos (categoria, limite_mensal, atualizado_em)
                VALUES (?, ?, ?)
                ON CONFLICT(categoria) DO UPDATE SET
                    limite_mensal = excluded.limite_mensal,
                    atualizado_em = excluded.atualizado_em
                """,
                (categoria, round(limite_mensal, 2), atualizado_em),
            )
            row = conn.execute(
                "SELECT * FROM orcamentos WHERE categoria = ?", (categoria,)
            ).fetchone()
        return dict(row)

    def get_budget(self, categoria: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM orcamentos WHERE categoria = ?", (categoria,)
            ).fetchone()
        return dict(row) if row else None

    def list_budgets(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM orcamentos ORDER BY categoria ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_expenses_for_month(self, year: int, month: int) -> list[dict[str, Any]]:
        prefix = f"{year:04d}-{month:02d}-"
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM despesas WHERE data LIKE ? ORDER BY data DESC, id DESC",
                (f"{prefix}%",),
            ).fetchall()
        items = [dict(r) for r in rows]
        for item in items:
            item["id"] = str(item["id"])
        return items

    def get_category_month_total(self, categoria: str, year: int, month: int) -> float:
        prefix = f"{year:04d}-{month:02d}-"
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(valor), 0.0) AS total
                FROM despesas
                WHERE categoria = ? AND data LIKE ?
                """,
                (categoria, f"{prefix}%"),
            ).fetchone()
        return round(float(row["total"]), 2)

    def search_expenses(
        self,
        *,
        categoria: str = "",
        texto: str = "",
        valor_min: float = 0.0,
        valor_max: float = 0.0,
        limite: int = 20,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if categoria:
            clauses.append("categoria = ?")
            params.append(categoria)
        if texto:
            clauses.append("LOWER(descricao) LIKE ?")
            params.append(f"%{texto.lower()}%")
        if valor_min > 0:
            clauses.append("valor >= ?")
            params.append(valor_min)
        if valor_max > 0:
            clauses.append("valor <= ?")
            params.append(valor_max)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM despesas {where_sql} ORDER BY data DESC, id DESC LIMIT ?"
        params.append(max(1, min(limite, 100)))

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        items = [dict(r) for r in rows]
        for item in items:
            item["id"] = str(item["id"])
        return items

    def add_reminder(
        self,
        *,
        titulo: str,
        valor: float,
        data_vencimento: str,
        categoria: str,
        arquivo_ics: str,
    ) -> dict[str, Any]:
        criado_em = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO lembretes (titulo, valor, data_vencimento, categoria, status, arquivo_ics, criado_em)
                VALUES (?, ?, ?, ?, 'pendente', ?, ?)
                """,
                (titulo, round(valor, 2), data_vencimento, categoria, arquivo_ics, criado_em),
            )
            reminder_id = int(cursor.lastrowid)
            row = conn.execute(
                "SELECT * FROM lembretes WHERE id = ?", (reminder_id,)
            ).fetchone()
        item = dict(row)
        item["id"] = str(item["id"])
        return item

    def list_reminders(
        self, year: int | None = None, month: int | None = None
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if year and month:
                prefix = f"{year:04d}-{month:02d}-"
                rows = conn.execute(
                    "SELECT * FROM lembretes WHERE data_vencimento LIKE ? ORDER BY data_vencimento ASC",
                    (f"{prefix}%",),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM lembretes ORDER BY data_vencimento ASC, id DESC"
                ).fetchall()
        items = [dict(r) for r in rows]
        for item in items:
            item["id"] = str(item["id"])
        return items

    def log_action(
        self, ferramenta: str, argumentos: dict[str, Any], resultado: dict[str, Any]
    ) -> None:
        criado_em = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO log_acoes (ferramenta, argumentos, resultado, criado_em)
                VALUES (?, ?, ?, ?)
                """,
                (
                    ferramenta,
                    json.dumps(argumentos, ensure_ascii=False),
                    json.dumps(resultado, ensure_ascii=False),
                    criado_em,
                ),
            )

    def list_action_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM log_acoes ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        logs: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["id"] = str(item["id"])
            item["argumentos"] = json.loads(item["argumentos"])
            item["resultado"] = json.loads(item["resultado"])
            logs.append(item)
        return logs

    def list_all_expenses(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM despesas ORDER BY data DESC, id DESC"
            ).fetchall()
        items = [dict(r) for r in rows]
        for item in items:
            item["id"] = str(item["id"])
        return items

    def reset_all(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                DELETE FROM despesas;
                DELETE FROM orcamentos;
                DELETE FROM lembretes;
                DELETE FROM log_acoes;
                """
            )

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
        existing_log_keys = {action_log_dedup_key(a) for a in self.list_action_logs(limit=500)}
        counts = {"despesas": 0, "orcamentos": 0, "lembretes": 0, "log_acoes": 0}

        with self._connect() as conn:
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
                key = expense_dedup_key(
                    {
                        "descricao": desc,
                        "valor": val,
                        "categoria": cat,
                        "data": dt,
                        "forma_pagamento": pay,
                    }
                )
                if key in existing_exp_keys:
                    continue
                conn.execute(
                    """
                    INSERT INTO despesas (descricao, valor, categoria, data, forma_pagamento, criado_em)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (desc, val, cat, dt, pay, criado_em),
                )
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
                atualizado_em = str(
                    raw.get("atualizado_em") or datetime.now().isoformat(timespec="seconds")
                )
                conn.execute(
                    """
                    INSERT INTO orcamentos (categoria, limite_mensal, atualizado_em)
                    VALUES (?, ?, ?)
                    ON CONFLICT(categoria) DO UPDATE SET
                        limite_mensal = excluded.limite_mensal,
                        atualizado_em = excluded.atualizado_em
                    """,
                    (cat, limite, atualizado_em),
                )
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
                cat = str(raw.get("categoria") or "moradia")
                status = str(raw.get("status") or "pendente")
                ics = str(raw.get("arquivo_ics") or "")
                criado_em = str(
                    raw.get("criado_em") or datetime.now().isoformat(timespec="seconds")
                )
                key = reminder_dedup_key(
                    {
                        "titulo": titulo,
                        "valor": val,
                        "data_vencimento": venc,
                        "categoria": cat,
                    }
                )
                if key in existing_rem_keys:
                    continue
                conn.execute(
                    """
                    INSERT INTO lembretes (titulo, valor, data_vencimento, categoria, status, arquivo_ics, criado_em)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (titulo, val, venc, cat, status, ics, criado_em),
                )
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
                args_json = json.dumps(
                    raw.get("argumentos") if isinstance(raw.get("argumentos"), dict) else {},
                    ensure_ascii=False,
                )
                res_json = json.dumps(
                    raw.get("resultado") if isinstance(raw.get("resultado"), dict) else {},
                    ensure_ascii=False,
                )
                conn.execute(
                    """
                    INSERT INTO log_acoes (ferramenta, argumentos, resultado, criado_em)
                    VALUES (?, ?, ?, ?)
                    """,
                    (ferramenta, args_json, res_json, criado_em),
                )
                existing_log_keys.add(key)
                counts["log_acoes"] += 1

        return counts


def create_repository(settings: Settings) -> FirestoreDatabase | FinanceDatabase:
    """Cria o repositório principal (Firebase Cloud Firestore por padrão, ou SQLite)."""
    if settings.storage_backend == "firestore":
        return FirestoreDatabase(settings.firebase)
    return FinanceDatabase(settings.db_path)
