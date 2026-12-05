from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class FirebaseConfig:
    api_key: str
    auth_domain: str
    project_id: str
    storage_bucket: str
    messaging_sender_id: str
    app_id: str
    measurement_id: str

    def to_web_dict(self) -> dict[str, str]:
        return {
            "apiKey": self.api_key,
            "authDomain": self.auth_domain,
            "projectId": self.project_id,
            "storageBucket": self.storage_bucket,
            "messagingSenderId": self.messaging_sender_id,
            "appId": self.app_id,
            "measurementId": self.measurement_id,
        }


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_model: str
    storage_backend: str
    firebase: FirebaseConfig
    data_dir: Path
    outputs_dir: Path
    db_path: Path

    @classmethod
    def load(
        cls,
        *,
        db_path: Path | None = None,
        outputs_dir: Path | None = None,
        storage_backend: str | None = None,
    ) -> "Settings":
        data_dir = BASE_DIR / "data"
        resolved_outputs = outputs_dir or Path(
            os.getenv("FINGUARD_OUTPUTS_DIR", str(BASE_DIR / "outputs"))
        )
        resolved_db = db_path or Path(
            os.getenv("FINGUARD_DB_PATH", str(data_dir / "finguard.db"))
        )

        resolved_db.parent.mkdir(parents=True, exist_ok=True)
        resolved_outputs.mkdir(parents=True, exist_ok=True)

        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        backend = (storage_backend or os.getenv("STORAGE_BACKEND", "firestore")).strip().lower()

        firebase = FirebaseConfig(
            api_key=os.getenv(
                "FIREBASE_API_KEY", "AIzaSyAnZMj9Xh3E5tGPGRyTYgCp_UAShbuydiY"
            ).strip(),
            auth_domain=os.getenv(
                "FIREBASE_AUTH_DOMAIN", "nerd-f7f06.firebaseapp.com"
            ).strip(),
            project_id=os.getenv("FIREBASE_PROJECT_ID", "nerd-f7f06").strip(),
            storage_bucket=os.getenv(
                "FIREBASE_STORAGE_BUCKET", "nerd-f7f06.firebasestorage.app"
            ).strip(),
            messaging_sender_id=os.getenv(
                "FIREBASE_MESSAGING_SENDER_ID", "133626817865"
            ).strip(),
            app_id=os.getenv(
                "FIREBASE_APP_ID", "1:133626817865:web:c2f16f93994b4e97b27e98"
            ).strip(),
            measurement_id=os.getenv(
                "FIREBASE_MEASUREMENT_ID", "G-LFM8JTQJ39"
            ).strip(),
        )

        return cls(
            gemini_api_key=api_key.strip(),
            gemini_model=model.strip(),
            storage_backend=backend,
            firebase=firebase,
            data_dir=resolved_db.parent,
            outputs_dir=resolved_outputs,
            db_path=resolved_db,
        )
