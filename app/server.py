from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.agent import FinGuardAgent, MissingApiKeyError
from app.config import BASE_DIR, Settings
from app.storage import (
    STORAGE_MODE_INFO,
    StorageManager,
    export_snapshot_to_csv,
    normalize_storage_mode,
    parse_csv_to_snapshot,
    parse_json_to_snapshot,
)
from app.tools import FinanceToolkit


class StoragePayload(BaseModel):
    storage_mode: str | None = None
    browser_state: dict[str, Any] | None = None


class ChatRequest(StoragePayload):
    message: str = Field(..., min_length=1, max_length=4000)


class StorageSwitchRequest(BaseModel):
    from_mode: str
    to_mode: str
    migrate: bool = True
    browser_state: dict[str, Any] | None = None
    target_browser_state: dict[str, Any] | None = None


class DataExportRequest(StoragePayload):
    format: str = Field(default="json")


class DataImportRequest(StoragePayload):
    format: str = Field(default="json")
    content: str = Field(..., min_length=1)
    replace: bool = False


def _list_output_files(outputs_dir: Path) -> list[dict[str, Any]]:
    if not outputs_dir.exists():
        return []
    files: list[dict[str, Any]] = []
    for path in sorted(outputs_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if path.is_file() and path.suffix.lower() in {".csv", ".md", ".ics"}:
            files.append(
                {
                    "name": path.name,
                    "ext": path.suffix.lower().lstrip("."),
                    "size_bytes": path.stat().st_size,
                    "download_url": f"/api/files/{path.name}",
                }
            )
    return files


def _build_dashboard(
    db: Any,
    toolkit: FinanceToolkit,
    outputs_dir: Path,
    *,
    storage_mode: str | None = None,
) -> dict[str, Any]:
    today = date.today()
    previous_db = toolkit.db
    toolkit.db = db
    try:
        resumo = toolkit._compute_monthly_summary(today.month, today.year)
    finally:
        toolkit.db = previous_db

    recent_expenses = db.get_expenses_for_month(today.year, today.month)[:15]
    reminders = db.list_reminders()
    files = _list_output_files(outputs_dir)
    action_logs = db.list_action_logs(limit=15)
    return {
        "storage_mode": storage_mode or normalize_storage_mode(getattr(db, "backend_name", "sqlite")),
        "backend": getattr(db, "backend_name", "sqlite"),
        "periodo": resumo["periodo"],
        "total_gasto": resumo["total_gasto"],
        "quantidade_despesas": resumo["quantidade_despesas"],
        "por_categoria": resumo["por_categoria"],
        "alertas": resumo["alertas"],
        "despesas_recentes": recent_expenses,
        "lembretes": reminders,
        "arquivos": files,
        "historico_acoes": action_logs,
    }


def create_app(
    settings: Settings | None = None,
    *,
    client: Any | None = None,
    repository: Any | None = None,
    firestore_repository: Any | None = None,
) -> FastAPI:
    cfg = settings or Settings.load()

    sqlite_repo = None
    firestore_repo = firestore_repository
    default_mode = normalize_storage_mode(cfg.storage_backend)
    if repository is not None:
        repo_backend = normalize_storage_mode(getattr(repository, "backend_name", default_mode))
        if repo_backend == "firestore":
            firestore_repo = repository
            default_mode = "firestore"
        else:
            sqlite_repo = repository
            default_mode = "sqlite"

    storage_manager = StorageManager(
        cfg,
        sqlite_repo=sqlite_repo,
        firestore_repo=firestore_repo,
        default_mode=default_mode,
    )
    initial_repo = storage_manager.get_repo(storage_manager.active_mode)
    toolkit = FinanceToolkit(initial_repo, cfg.outputs_dir)
    agent = FinGuardAgent(cfg, toolkit, client=client)
    repo_lock = threading.Lock()

    app = FastAPI(
        title="FinGuard AI — Agente Financeiro com Gemini + Firebase",
        version="2.1.0",
    )

    static_index = BASE_DIR / "static" / "index.html"

    def _resolve_repo(
        storage_mode: str | None,
        browser_state: dict[str, Any] | None,
    ) -> tuple[str, Any]:
        mode = normalize_storage_mode(storage_mode or storage_manager.active_mode)
        repo = storage_manager.get_repo(mode, browser_state=browser_state)
        return mode, repo

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        if not static_index.exists():
            return HTMLResponse("<h1>FinGuard AI</h1><p>Interface não encontrada.</p>")
        return HTMLResponse(static_index.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        active = storage_manager.active_mode
        active_repo = storage_manager.get_repo(active)
        return {
            "status": "ok",
            "model": cfg.gemini_model,
            "api_key_configured": bool(cfg.gemini_api_key or client is not None),
            "storage_mode": active,
            "storage_backend": getattr(active_repo, "backend_name", active),
            "firebase_project_id": cfg.firebase.project_id,
            "tools": [fn.__name__ for fn in toolkit.as_callables()],
        }

    @app.get("/api/firebase-config")
    def firebase_config() -> dict[str, str]:
        return cfg.firebase.to_web_dict()

    @app.get("/api/storage")
    def get_storage() -> dict[str, Any]:
        return {
            "active_mode": storage_manager.active_mode,
            "available_modes": STORAGE_MODE_INFO,
            "firebase_project_id": cfg.firebase.project_id,
        }

    @app.post("/api/storage/switch")
    def switch_storage(payload: StorageSwitchRequest) -> dict[str, Any]:
        with repo_lock:
            try:
                outcome = storage_manager.switch_mode(
                    payload.from_mode,
                    payload.to_mode,
                    migrate=payload.migrate,
                    browser_state=payload.browser_state,
                    target_browser_state=payload.target_browser_state,
                )
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=500,
                    detail=f"Falha ao migrar dados para '{payload.to_mode}': {exc}",
                ) from exc

            target_repo = outcome["target_repo"]
            to_mode = outcome["to_mode"]
            if to_mode != "browser":
                toolkit.db = target_repo
            dashboard = _build_dashboard(
                target_repo, toolkit, cfg.outputs_dir, storage_mode=to_mode
            )

        return {
            "status": "sucesso",
            "from_mode": outcome["from_mode"],
            "to_mode": to_mode,
            "active_mode": to_mode,
            "migrated_counts": outcome["migrated"],
            "browser_state": outcome["browser_state"],
            "dashboard": dashboard,
        }

    @app.get("/api/dashboard")
    def dashboard_get(storage_mode: str | None = Query(default=None)) -> dict[str, Any]:
        with repo_lock:
            mode, repo = _resolve_repo(storage_mode, None)
            return _build_dashboard(repo, toolkit, cfg.outputs_dir, storage_mode=mode)

    @app.post("/api/dashboard")
    def dashboard_post(payload: StoragePayload) -> dict[str, Any]:
        with repo_lock:
            mode, repo = _resolve_repo(payload.storage_mode, payload.browser_state)
            return _build_dashboard(repo, toolkit, cfg.outputs_dir, storage_mode=mode)

    @app.post("/api/chat")
    def chat(payload: ChatRequest) -> dict[str, Any]:
        with repo_lock:
            mode, repo = _resolve_repo(payload.storage_mode, payload.browser_state)
            previous_db = toolkit.db
            toolkit.db = repo
            try:
                turn = agent.chat(payload.message)
            except MissingApiKeyError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=500,
                    detail=f"Erro ao consultar o Gemini: {exc}",
                ) from exc
            finally:
                if mode == "browser":
                    toolkit.db = previous_db

            dashboard = _build_dashboard(repo, toolkit, cfg.outputs_dir, storage_mode=mode)
            browser_state = repo.export_snapshot() if mode == "browser" else None

        return {
            **turn.to_dict(),
            "storage_mode": mode,
            "browser_state": browser_state,
            "dashboard": dashboard,
        }

    @app.post("/api/chat/stream")
    def chat_stream(payload: ChatRequest) -> StreamingResponse:
        def event_generator() -> Iterator[str]:
            with repo_lock:
                mode, repo = _resolve_repo(payload.storage_mode, payload.browser_state)
                previous_db = toolkit.db
                toolkit.db = repo
                try:
                    for event in agent.chat_stream(payload.message):
                        if event.get("type") == "done":
                            dashboard = _build_dashboard(
                                repo, toolkit, cfg.outputs_dir, storage_mode=mode
                            )
                            browser_state = (
                                repo.export_snapshot() if mode == "browser" else None
                            )
                            enriched = {
                                **event,
                                **event["result"],
                                "storage_mode": mode,
                                "browser_state": browser_state,
                                "dashboard": dashboard,
                            }
                            yield json.dumps(enriched, ensure_ascii=False) + "\n"
                        else:
                            yield json.dumps(event, ensure_ascii=False) + "\n"
                except MissingApiKeyError as exc:
                    yield json.dumps(
                        {"type": "error", "detail": str(exc)}, ensure_ascii=False
                    ) + "\n"
                except Exception as exc:  # noqa: BLE001
                    yield json.dumps(
                        {"type": "error", "detail": f"Erro ao consultar o Gemini: {exc}"},
                        ensure_ascii=False,
                    ) + "\n"
                finally:
                    if mode == "browser":
                        toolkit.db = previous_db

        return StreamingResponse(
            event_generator(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache"},
        )

    @app.post("/api/demo/seed")
    def seed_demo(payload: StoragePayload | None = None) -> dict[str, Any]:
        req = payload or StoragePayload()
        with repo_lock:
            mode, repo = _resolve_repo(req.storage_mode, req.browser_state)
            previous_db = toolkit.db
            toolkit.db = repo
            try:
                toolkit.seed_demo_data()
            finally:
                if mode == "browser":
                    toolkit.db = previous_db
            dashboard = _build_dashboard(repo, toolkit, cfg.outputs_dir, storage_mode=mode)
            browser_state = repo.export_snapshot() if mode == "browser" else None

        return {
            "status": "sucesso",
            "storage_mode": mode,
            "browser_state": browser_state,
            "dashboard": dashboard,
        }

    @app.post("/api/reset")
    def reset_all(payload: StoragePayload | None = None) -> dict[str, Any]:
        req = payload or StoragePayload()
        with repo_lock:
            mode, repo = _resolve_repo(req.storage_mode, req.browser_state)
            repo.reset_all()
            agent.reset_conversation()
            if cfg.outputs_dir.exists():
                for path in cfg.outputs_dir.iterdir():
                    if path.is_file() and path.suffix.lower() in {".csv", ".md", ".ics"}:
                        path.unlink(missing_ok=True)
            dashboard = _build_dashboard(repo, toolkit, cfg.outputs_dir, storage_mode=mode)
            browser_state = repo.export_snapshot() if mode == "browser" else None

        return {
            "status": "sucesso",
            "storage_mode": mode,
            "browser_state": browser_state,
            "dashboard": dashboard,
        }

    @app.post("/api/data/export")
    def export_data_post(payload: DataExportRequest) -> dict[str, Any]:
        fmt = payload.format.strip().lower()
        if fmt not in ("json", "csv"):
            raise HTTPException(
                status_code=400, detail="Formato inválido. Use 'json' ou 'csv'."
            )

        with repo_lock:
            mode, repo = _resolve_repo(payload.storage_mode, payload.browser_state)
            snapshot = repo.export_snapshot()

        stamp = date.today().isoformat()
        if fmt == "csv":
            content = export_snapshot_to_csv(snapshot)
            filename = f"finguard_despesas_{stamp}.csv"
            mime = "text/csv; charset=utf-8"
        else:
            content = json.dumps(snapshot, ensure_ascii=False, indent=2)
            filename = f"finguard_backup_{stamp}.json"
            mime = "application/json; charset=utf-8"

        return {
            "status": "sucesso",
            "storage_mode": mode,
            "filename": filename,
            "mime_type": mime,
            "content": content,
            "counts": {
                "despesas": len(snapshot.get("despesas", [])),
                "orcamentos": len(snapshot.get("orcamentos", [])),
                "lembretes": len(snapshot.get("lembretes", [])),
            },
        }

    @app.get("/api/data/export")
    def export_data_get(
        format: str = Query(default="json"),
        storage_mode: str | None = Query(default=None),
    ) -> Response:
        fmt = format.strip().lower()
        if fmt not in ("json", "csv"):
            raise HTTPException(
                status_code=400, detail="Formato inválido. Use 'json' ou 'csv'."
            )

        with repo_lock:
            _, repo = _resolve_repo(storage_mode, None)
            snapshot = repo.export_snapshot()

        stamp = date.today().isoformat()
        if fmt == "csv":
            body = export_snapshot_to_csv(snapshot)
            filename = f"finguard_despesas_{stamp}.csv"
            media_type = "text/csv; charset=utf-8"
        else:
            body = json.dumps(snapshot, ensure_ascii=False, indent=2)
            filename = f"finguard_backup_{stamp}.json"
            media_type = "application/json; charset=utf-8"

        return Response(
            content=body,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/data/import")
    def import_data(payload: DataImportRequest) -> dict[str, Any]:
        fmt = payload.format.strip().lower()
        if fmt not in ("json", "csv"):
            raise HTTPException(
                status_code=400, detail="Formato inválido. Use 'json' ou 'csv'."
            )

        try:
            snapshot = (
                parse_json_to_snapshot(payload.content)
                if fmt == "json"
                else parse_csv_to_snapshot(payload.content)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with repo_lock:
            mode, repo = _resolve_repo(payload.storage_mode, payload.browser_state)
            imported = repo.import_snapshot(snapshot, replace=payload.replace)
            dashboard = _build_dashboard(repo, toolkit, cfg.outputs_dir, storage_mode=mode)
            browser_state = repo.export_snapshot() if mode == "browser" else None

        return {
            "status": "sucesso",
            "storage_mode": mode,
            "imported_counts": imported,
            "browser_state": browser_state,
            "dashboard": dashboard,
        }

    @app.get("/api/files/{filename}")
    def download_file(filename: str) -> FileResponse:
        safe_name = Path(filename).name
        if safe_name != filename:
            raise HTTPException(status_code=400, detail="Nome de arquivo inválido.")
        target = (cfg.outputs_dir / safe_name).resolve()
        if target.parent != cfg.outputs_dir.resolve() or not target.exists():
            raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
        return FileResponse(path=target, filename=safe_name)

    return app


app = create_app()
