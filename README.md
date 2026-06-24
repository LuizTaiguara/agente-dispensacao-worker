# agente-dispensacao-worker

Worker do **agente de email da Dispensação** (CEO-UFPE / EP08 — issue CEO-275).

Lê a caixa Gmail do grupo por IMAP, extrai uma solicitação estruturada de cada
email via LLM (Claude/OpenRouter) e envia como **rascunho** ao backend de estoque
(`POST /rascunhos`). Quem aprova/descarta é o almoxarife, na tela de triagem.

> Projeto **separado** do repositório de estoque (que é TS/Express). O worker só
> conversa com o backend pela rota `/rascunhos` — nunca toca o banco direto.

## Arquitetura (resumo)

```
3 caixas @ufpe.br ──auto-forward──▶ agente_ho@gmail.com ──IMAP──▶ [worker]
                                                                      │
                          skip barato → dedupe → LLM (extração) ──────┤
                                                                      ▼
                                              POST /rascunhos  ──▶  backend estoque
                                                                      ▼
                                                          tela de triagem (almoxarife)
```

As três regras de ouro do agente:
- **nunca duplique** → dedupe por `Message-ID` (fallback hash de conteúdo) + `UNIQUE` no banco
- **nunca gaste à toa** → filtro de skip (no-reply/bulk/vazio) **antes** do LLM
- **nunca perca em silêncio** → falha/baixa-confiança do LLM ainda grava rascunho com o email cru

## Módulos

| Arquivo | Responsabilidade |
|---|---|
| `config.py` | Settings via env (`.env` em dev, fly secrets em prod) |
| `imap_mailbox.py` | Leitura IMAP real (`imap-tools`), `mark_seen=False` |
| `email_parsing.py` | Skip barato, corte de thread/assinatura, idempotência, remetente real |
| `llm.py` | Tool `submit_solicitacao` (strict) + OpenRouter + breaker + fallback |
| `circuit_breaker.py` | Three-state breaker (adaptado do duquexpress) |
| `backend_client.py` | `POST /rascunhos` com auth de serviço |
| `ingestion.py` | Loop: normaliza → skip → dedupe → extrai → envia → marca SEEN no sucesso |
| `main.py` | Entrypoint (loop de poll ou `RUN_ONCE`) |

## Rodar

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
cp .env.example .env        # preencha IMAP_PASS, AGENTE_TOKEN, OPENROUTER_API_KEY
.venv/bin/python -m agente.main          # loop contínuo
RUN_ONCE=true .venv/bin/python -m agente.main   # um ciclo (cron/fly machines)
```

## Testes

```bash
.venv/bin/python -m pytest -q
```

20 testes cobrem parsing, skip, idempotência, resgate de remetente e o invariante
do loop (só marca SEEN no sucesso; falha de backend reprocessa; dedupe não reenvia).
Não exercitam IMAP/OpenRouter reais (mailbox fake + LLM stubbado).

## Pré-requisitos de produção (fora do código — CEO-273)

- [ ] Caixa `agente_ho@gmail.com` criada, 2FA + App Password gerado
- [ ] Auto-forward de servidor das 3 caixas da Dispensação → `agente_ho@gmail.com`
- [ ] Email de teste confirmando que `From:` e `Message-ID` originais chegam preservados
- [ ] Backend com `AGENTE_TOKEN` configurado (mesmo segredo do `.env` aqui)

Ver `docs/adr/ADR-0004.md` no repo de estoque para a decisão de arquitetura
(IMAP direto nas caixas `@ufpe.br` está bloqueado pela TI da UFPE).
