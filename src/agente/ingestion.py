"""Loop de ingestão IMAP — orquestra a passagem de um email a rascunho.

A forma correta (skill email-ingestion-imap):
  fetch(seen=False, mark_seen=False) → para cada email:
    1. normaliza (corpo limpo, headers, anexo)
    2. skip barato (no-reply/bulk/vazio) ANTES do LLM
    3. dedupe por chave de idempotência (otimização; o UNIQUE do banco é a verdade)
    4. extrai via LLM (nunca levanta — baixa confiança ainda vira rascunho)
    5. POST /rascunhos
    6. marca \\Seen SÓ no sucesso (crash no meio = reprocessa, dedupe protege)

A leitura concreta do IMAP é injetada (Protocol MailboxReader) pra testar o
fluxo sem servidor de email.
"""

from __future__ import annotations

from typing import Protocol

import structlog

from agente import backend_client
from agente.config import settings
from agente.email_parsing import (
    EmailNormalizado,
    chave_idempotencia,
    eh_pedido_candidato,
    remetente_real,
)
from agente.llm import extrair

log = structlog.get_logger()


class MailboxReader(Protocol):
    """Abstração mínima da caixa — implementada com imap-tools em prod, fake em teste."""

    def buscar_nao_lidos(self, limite: int) -> list[tuple[str, EmailNormalizado]]:
        """Retorna [(uid, email)] dos não-lidos SEM marcar SEEN."""
        ...

    def marcar_lido(self, uid: str) -> None:
        """Marca \\Seen no email — chamado só após processamento bem-sucedido."""
        ...


# Chaves já processadas neste processo — otimização pra economizar LLM dentro do
# mesmo ciclo. A unicidade autoritativa entre ciclos/caixas é o UNIQUE do banco.
_vistos_no_processo: set[str] = set()


async def processar_email(uid: str, email: EmailNormalizado) -> bool:
    """Processa um email. True = pode marcar SEEN (sucesso ou skip deliberado).

    False = falha transitória (rede/backend) → deixa UNSEEN pro próximo poll.
    """
    candidato, motivo = eh_pedido_candidato(email)
    if not candidato:
        log.info("ingestion.skip", uid=uid, motivo=motivo, assunto=email.assunto[:60])
        return True  # skip deliberado: marca SEEN pra não reavaliar sempre

    chave = chave_idempotencia(email)
    if chave in _vistos_no_processo:
        log.info("ingestion.dedupe_processo", uid=uid, chave=chave)
        return True

    # Resgata o remetente real se o From: for a caixa de forward (Plano B).
    rem_email, rem_nome = remetente_real(email)

    # Extração — nunca levanta; baixa confiança vira rascunho sinalizado.
    solicitacao = await extrair(email.corpo_limpo, email.assunto)

    resultado = await backend_client.enviar_rascunho(
        message_id=chave,
        email_cru=email.corpo_cru,
        remetente_email=rem_email,
        remetente_nome=rem_nome,
        solicitacao=solicitacao,
        tem_anexo=email.tem_anexo,
    )
    if not resultado.ok:
        # Falha de backend/rede: NÃO marca SEEN → reprocessa no próximo poll.
        # Dedupe (memória + UNIQUE no banco) garante que não duplica.
        log.warning("ingestion.envio_falhou", uid=uid, status=resultado.status)
        return False

    _vistos_no_processo.add(chave)
    log.info(
        "ingestion.rascunho_ok",
        uid=uid,
        chave=chave,
        ja_existia=resultado.ja_existia,
        itens=len(solicitacao.itens),
        confianca=solicitacao.confianca_geral,
    )
    return True


async def rodar_ciclo(mailbox: MailboxReader) -> dict[str, int]:
    """Um ciclo de poll. Retorna contadores pra log/observabilidade."""
    contadores = {"lidos": 0, "rascunhos": 0, "skips": 0, "falhas": 0}
    emails = mailbox.buscar_nao_lidos(settings.max_emails_per_poll)
    contadores["lidos"] = len(emails)

    for uid, email in emails:
        ok = await processar_email(uid, email)
        if ok:
            mailbox.marcar_lido(uid)
            contadores["rascunhos"] += 1
        else:
            contadores["falhas"] += 1

    log.info("ingestion.ciclo", **contadores)
    return contadores
