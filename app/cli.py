from __future__ import annotations

import json
import sys

from app.agent import FinGuardAgent, MissingApiKeyError
from app.config import Settings
from app.database import create_repository
from app.tools import FinanceToolkit


def main() -> None:
    settings = Settings.load()
    db = create_repository(settings)
    toolkit = FinanceToolkit(db, settings.outputs_dir)
    agent = FinGuardAgent(settings, toolkit)

    print("=" * 70)
    print("  FinGuard AI — Clara (Analista Financeira com Gemini + Firebase)")
    print(
        f"  Modelo: {settings.gemini_model} | Backend: {db.backend_name} "
        f"(projeto: {settings.firebase.project_id})"
    )
    print("  Comandos: /demo  /resumo  /limpar  /sair")
    print("=" * 70)

    if not settings.gemini_api_key:
        print(
            "\n[AVISO] GEMINI_API_KEY não encontrada no .env.\n"
        )

    while True:
        try:
            user_input = input("\nVocê > ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nEncerrando FinGuard AI. Até logo!")
            break

        if not user_input:
            continue
        if user_input.lower() in {"/sair", "sair", "exit", "quit"}:
            print("Até logo! Suas finanças continuam salvas no Firebase.")
            break
        if user_input.lower() == "/demo":
            resumo = toolkit.seed_demo_data()
            print(
                f"[DEMO] Cenário gravado no Firebase! Total no mês {resumo['periodo']}: "
                f"R$ {resumo['total_gasto']:.2f} ({resumo['quantidade_despesas']} despesas)."
            )
            continue
        if user_input.lower() == "/resumo":
            resumo = toolkit.consultar_resumo_mensal()
            print(json.dumps(resumo, ensure_ascii=False, indent=2))
            continue
        if user_input.lower() == "/limpar":
            db.reset_all()
            agent.reset_conversation()
            print("[OK] Coleções no Firebase e conversa limpos.")
            continue

        try:
            result = agent.chat(user_input)
        except MissingApiKeyError as exc:
            print(f"\n[CONFIGURAÇÃO NECESSÁRIA] {exc}")
            continue
        except Exception as exc:  # noqa: BLE001
            print(f"\n[ERRO] {exc}", file=sys.stderr)
            continue

        if result.tool_calls:
            print("\n--- Ações reais executadas via Function Calling ---")
            for tc in result.tool_calls:
                status_icon = "OK" if tc.ok else "ERRO"
                print(
                    f"  [{status_icon}] {tc.name}({json.dumps(tc.args, ensure_ascii=False)}) "
                    f"[{tc.duration_ms} ms]"
                )
            print("---------------------------------------------------")

        print(f"\nClara > {result.reply}")


if __name__ == "__main__":
    main()
