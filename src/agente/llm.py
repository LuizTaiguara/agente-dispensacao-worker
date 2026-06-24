"""Extração por LLM (Claude via OpenRouter) — tool `submit_solicitacao`.

Adaptação enxuta do padrão do duquexpress (core/llm): tool calling com
`strict: true`, `tool_choice` forçado, `parallel_tool_calls: false`, circuit
breaker e fallback de modelo. Sem a parte de conversa/WhatsApp (email é one-shot).

Regra de ouro implementada aqui: "nunca perca em silêncio" — se o LLM falhar ou
devolver baixa confiança, `extrair` ainda retorna uma Solicitacao (itens vazios +
confiança 0), e o worker grava o rascunho com o email cru pro almoxarife triar.

Referência: skill llm-extracao-openrouter.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import structlog
from pydantic import BaseModel, Field, ValidationError

from agente.circuit_breaker import CircuitBreaker
from agente.config import settings

log = structlog.get_logger()

UNIDADES = [
    "caixa", "tubo", "seringa", "kit", "pacote", "rolo",
    "unidade", "frasco", "bastão", "folha", "par",
]

# Tool como constante de módulo — preserva ordem de chave (não invalida cache).
SUBMIT_SOLICITACAO_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_solicitacao",
        "strict": True,
        "description": (
            "Registra a solicitação extraída de um email da dispensação. "
            "SEMPRE chame esta tool — nunca responda em texto livre."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "remetente_nome": {
                    "type": ["string", "null"],
                    "description": "Nome do solicitante se identificável no corpo/assinatura. Null se não.",
                },
                "setor_mencionado": {
                    "type": ["string", "null"],
                    "description": "Setor/destino mencionado (ex: 'CEO', 'CME'). Null se não citado.",
                },
                "justificativa": {
                    "type": ["string", "null"],
                    "description": "Motivo do pedido em uma frase, se o email der. Null se ausente.",
                },
                "itens": {
                    "type": "array",
                    "description": "Itens solicitados. Vazio se o email não pede material claramente.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "descricao_livre": {
                                "type": "string",
                                "description": "O item como escrito no email (ex: 'luva nitrílica M').",
                            },
                            "quantidade": {
                                "type": "integer",
                                "minimum": 1,
                                "description": "Quantidade pedida (>=1). Se o email não diz, use 1 e marque baixa confiança.",
                            },
                            "unidade_palpite": {
                                "type": ["string", "null"],
                                "enum": [*UNIDADES, None],
                                "description": "Palpite de unidade do enum do sistema. Null se incerto.",
                            },
                            "produto_id_palpite": {
                                "type": ["integer", "null"],
                                "description": "ID do produto do catálogo se houver match claro. Null se incerto.",
                            },
                            "confianca": {
                                "type": "number",
                                "minimum": 0,
                                "maximum": 1,
                                "description": "0..1 de quão certo está deste item. <0.6 = revisar com atenção.",
                            },
                        },
                        "required": [
                            "descricao_livre", "quantidade", "unidade_palpite",
                            "produto_id_palpite", "confianca",
                        ],
                        "additionalProperties": False,
                    },
                },
                "confianca_geral": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1,
                    "description": "0..1 de quão confiante está que isto é um pedido de material real e bem extraído.",
                },
            },
            "required": [
                "remetente_nome", "setor_mencionado", "justificativa",
                "itens", "confianca_geral",
            ],
            "additionalProperties": False,
        },
    },
}

_TOOL_CHOICE: dict[str, Any] = {
    "type": "function",
    "function": {"name": "submit_solicitacao"},
}

_SYSTEM = """Você extrai pedidos de material de emails da Central de Esterilização \
de uma faculdade de odontologia (UFPE). Cada email é independente (one-shot).

Regras de extração (não negociáveis):
1. Quantidade ausente → quantidade=1 e confianca baixa (nunca chute alto).
2. Unidade ausente ou ambígua → unidade_palpite=null.
3. Erro de digitação óbvio → normalize ("cixas" → caixa).
4. Sem match claro no catálogo → produto_id_palpite=null (vira descrição livre).
5. Linha que claramente não é material de estoque (impressão, serviço) → \
extraia como descricao_livre mesmo assim. VOCÊ NUNCA descarta — quem descarta é \
o almoxarife na triagem.

Você NÃO inventa IDs de produto: só use produto_id_palpite se houver um match \
inequívoco com o catálogo fornecido; na dúvida, null."""


class ItemExtraido(BaseModel):
    descricao_livre: str
    quantidade: int = Field(ge=1)
    unidade_palpite: str | None = None
    produto_id_palpite: int | None = None
    confianca: float = Field(ge=0, le=1)


class Solicitacao(BaseModel):
    remetente_nome: str | None = None
    setor_mencionado: str | None = None
    justificativa: str | None = None
    itens: list[ItemExtraido] = Field(default_factory=list)
    confianca_geral: float = Field(ge=0, le=1, default=0.0)


# Breaker compartilhado do processo (mesma premissa do duque: instância única).
_breaker = CircuitBreaker(threshold=5, open_seconds=30.0)


def _system_prompt(catalogo: str | None) -> str:
    if catalogo:
        return f"{_SYSTEM}\n\nCatálogo (id → nome → categoria → unidade):\n{catalogo}"
    return _SYSTEM


def _payload(model: str, corpo: str, assunto: str, catalogo: str | None) -> dict[str, Any]:
    user = f"Assunto: {assunto}\n\nCorpo do email:\n{corpo}"
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": _system_prompt(catalogo)},
            {"role": "user", "content": user},
        ],
        "tools": [SUBMIT_SOLICITACAO_TOOL],
        "tool_choice": _TOOL_CHOICE,
        "parallel_tool_calls": False,
        "temperature": 0.0,
        "max_tokens": 1500,
    }


def _solicitacao_from_response(data: dict[str, Any]) -> Solicitacao:
    """Lê o tool_call e valida. Levanta se vier malformado (chamador trata)."""
    message = data["choices"][0]["message"]
    tool_calls = message.get("tool_calls") or []
    if not tool_calls:
        raise ValueError("LLM não chamou submit_solicitacao (sem tool_call)")
    args_raw = (tool_calls[0].get("function") or {}).get("arguments") or "{}"
    return Solicitacao.model_validate(json.loads(args_raw))


async def _chamar(client: httpx.AsyncClient, model: str, corpo: str, assunto: str,
                  catalogo: str | None) -> Solicitacao:
    resp = await client.post("/chat/completions", json=_payload(model, corpo, assunto, catalogo))
    resp.raise_for_status()
    data = resp.json()
    usage = data.get("usage") or {}
    log.info("llm.usage", model=data.get("model"),
             prompt_tokens=usage.get("prompt_tokens"),
             completion_tokens=usage.get("completion_tokens"),
             cost_usd=usage.get("cost"))
    return _solicitacao_from_response(data)


async def extrair(corpo: str, assunto: str, *, catalogo: str | None = None) -> Solicitacao:
    """Extrai a solicitação. NUNCA levanta pro chamador.

    Ordem de defesa: breaker → primário → fallback de modelo → Solicitacao vazia
    de baixa confiança (o worker ainda grava o rascunho — "nunca perca em silêncio").
    """
    if not settings.openrouter_api_key:
        log.warning("llm.sem_api_key", acao="grava rascunho de baixa confiança")
        return Solicitacao(confianca_geral=0.0)

    headers = {
        "Authorization": f"Bearer {settings.openrouter_api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/grupo5ds/agente-dispensacao",
        "X-Title": "Agente Dispensacao CEO-UFPE",
    }
    async with httpx.AsyncClient(
        base_url=settings.openrouter_base_url.rstrip("/"),
        headers=headers,
        timeout=settings.llm_timeout_seconds,
    ) as client:
        if not _breaker.allow():
            log.warning("llm.breaker_aberto")
            return await _tentar_fallback(client, corpo, assunto, catalogo)

        try:
            sol = await _chamar(client, settings.openrouter_model, corpo, assunto, catalogo)
            _breaker.record_success()
            return sol
        except (httpx.HTTPError, ValidationError, ValueError, json.JSONDecodeError) as exc:
            _breaker.record_failure()
            log.warning("llm.primario_falhou", erro=str(exc), modelo=settings.openrouter_model)
            return await _tentar_fallback(client, corpo, assunto, catalogo)


async def _tentar_fallback(client: httpx.AsyncClient, corpo: str, assunto: str,
                           catalogo: str | None) -> Solicitacao:
    """Tenta o modelo de fallback uma vez; se falhar, devolve vazio de baixa confiança."""
    fb = settings.llm_fallback_model
    if not fb or fb == settings.openrouter_model:
        return Solicitacao(confianca_geral=0.0)
    try:
        sol = await _chamar(client, fb, corpo, assunto, catalogo)
        log.info("llm.fallback_recuperou", modelo=fb)
        return sol
    except (httpx.HTTPError, ValidationError, ValueError, json.JSONDecodeError) as exc:
        log.warning("llm.fallback_falhou", erro=str(exc), modelo=fb)
        # Nunca perde em silêncio: rascunho de baixa confiança com o email cru.
        return Solicitacao(confianca_geral=0.0)
