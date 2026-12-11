# FinGuard AI — Clara (Agente Financeiro com Gemini + Firebase)

> Projeto desenvolvido durante um hackathon no DevFest 2026 Recife, em 90m.

Agente de IA funcional construído com **`google-genai` (Gemini)** que resolve um problema real do dia a dia: **controle financeiro pessoal/MEI, prevenção de estouro de orçamento e alertas de vencimento de contas**, sem planilhas manuais.

Ele **não é um chat de perguntas e respostas**: possui **persona definida (*Clara*)**, **tomada de decisão autônoma** e executa **7 ações reais via Function Calling**, com pensamento explícito, streaming agêntico e 3 modos de salvamento com migração automática.

## Principais Recursos
- **Persona e Decisão (`app/persona.py`):** *Clara*, analista financeira pragmática, objetiva e empática que classifica gastos automaticamente, encadeia múltiplas ferramentas no mesmo turno, recusa chutar valores obrigatórios e alerta proativamente quando uma categoria atinge `>= 80%` ou estoura `>= 100%` do orçamento.
- **Gemini Thinking & Streaming Agêntico (`app/agent.py`):** utiliza `gemini-3.5-flash-lite` com `ThinkingConfig(include_thoughts=True, thinking_budget=1024)` e streaming NDJSON (`POST /api/chat/stream`), exibindo pensamento e ferramentas chamadas no topo (colapsado automaticamente ao gerar a resposta final em Markdown).
- **7 Ferramentas Reais (Function Calling — `app/tools.py`):**
  1. `registrar_despesa` — registra gastos e avalia o orçamento da categoria na hora.
  2. `definir_limite_categoria` — cria ou atualiza o teto mensal por categoria.
  3. `consultar_resumo_mensal` — consolida gastos, participação %, alertas e lembretes do mês.
  4. `buscar_lancamentos` — filtra lançamentos por categoria, palavra-chave e faixa de valor.
  5. `remover_despesa` — exclui lançamento incorreto pelo ID.
  6. `criar_lembrete_pagamento` — agenda conta a pagar e gera arquivo de calendário `.ics` real com alarme 1 dia antes.
  7. `exportar_relatorio_mensal` — gera planilha `.csv` (pronta para Excel PT-BR) e resumo executivo `.md`.
- **3 Formas de Salvamento com Migração Automática (`app/storage.py`):**
  - **Padrão (SQLite):** banco local em `data/finguard.db` (`app/database.py`).
  - **Nuvem (Firebase Cloud Firestore):** sincronização em tempo real com Cloud Firestore + Analytics (`app/firestore_db.py`).
  - **Local (Navegador):** persistência em `localStorage` com `MemoryDatabase`.
  - Ao trocar de modo na interface, os dados são migrados automaticamente de forma idempotente (sem duplicações).
- **Importação e Exportação (`JSON` e `CSV`):** backup completo em JSON, exportação de planilha CSV e importação com drag-and-drop (mesclando ou substituindo dados).

## Como Configurar e Executar

1. **Crie e ative o ambiente virtual e instale as dependências:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
2. **Configure sua chave do Gemini (Google AI Studio):**
   ```powershell
   Copy-Item .env.example .env
   # Edite .env e preencha GEMINI_API_KEY=...
   ```
3. **Interface Web (Chat centralizado + Drawer financeiro + Barra lateral expansível):**
   ```powershell
   uvicorn app.server:app --reload
   ```
   Acesse **`http://127.0.0.1:8000`**.

4. **Modo Terminal (CLI):**
   ```powershell
   python -m app.cli
   ```

## Testes Automatizados
```powershell
pytest -v
```
