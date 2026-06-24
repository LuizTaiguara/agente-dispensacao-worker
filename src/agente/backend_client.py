"""Cliente do backend de estoque — POST /rascunhos (auth de serviço).

O backend é o dono único do banco. O worker só ENVIA o rascunho; a idempotência
(INSERT ... ON CONFLICT (message_id) DO NOTHING) e a promoção a pedido moram lá.

Referência: skill agente-dispensacao-rascunho.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
import structlog

from agente.config import settings
from agente.llm import Solicitacao

log = structlog.get_logger()


@dataclass(frozen=True)
class ResultadoEnvio:
    ok: bool
    status: int | None
    ja_existia: bool   # 200/409 por conflito de message_id (não é erro)


def _payload_rascunho(
    *,
    message_id: str,
    email_cru: str,
    remetente_email: str | None,
    remetente_nome: str | None,
    solicitacao: Solicitacao,
    tem_anexo: bool,
) -> dict:
    """Monta o corpo do POST /rascunhos a partir da extração.

    `jsonExtraido` carrega a saída completa da tool (itens com palpites e
    confiança) pra triagem renderizar; `remetenteNome` cai pro palpite do LLM
    se o parsing de header não achou.
    """
    return {
        "messageId": message_id,
        "emailCru": email_cru,
        "remetenteEmail": remetente_email,
        "remetenteNome": remetente_nome or solicitacao.remetente_nome,
        "jsonExtraido": solicitacao.model_dump(),
        "confiancaGeral": solicitacao.confianca_geral,
        "temAnexo": tem_anexo,
    }


async def enviar_rascunho(
    *,
    message_id: str,
    email_cru: str,
    remetente_email: str | None,
    remetente_nome: str | None,
    solicitacao: Solicitacao,
    tem_anexo: bool,
) -> ResultadoEnvio:
    """POST /rascunhos. Retorna ResultadoEnvio (nunca levanta).

    Conflito de idempotência (rascunho já existe) é sucesso, não erro — o worker
    pode marcar o email como SEEN do mesmo jeito.
    """
    payload = _payload_rascunho(
        message_id=message_id,
        email_cru=email_cru,
        remetente_email=remetente_email,
        remetente_nome=remetente_nome,
        solicitacao=solicitacao,
        tem_anexo=tem_anexo,
    )
    url = f"{settings.backend_base_url.rstrip('/')}/rascunhos"
    headers = {"Authorization": f"Bearer {settings.agente_token}"}

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        log.error("backend.rascunho.falha_rede", erro=str(exc), message_id=message_id)
        return ResultadoEnvio(ok=False, status=None, ja_existia=False)

    if resp.status_code in (200, 201):
        log.info("backend.rascunho.gravado", status=resp.status_code, message_id=message_id)
        return ResultadoEnvio(ok=True, status=resp.status_code, ja_existia=resp.status_code == 200)
    if resp.status_code == 409:
        log.info("backend.rascunho.ja_existia", message_id=message_id)
        return ResultadoEnvio(ok=True, status=409, ja_existia=True)

    log.error(
        "backend.rascunho.erro",
        status=resp.status_code,
        body_preview=resp.text[:200],
        message_id=message_id,
    )
    return ResultadoEnvio(ok=False, status=resp.status_code, ja_existia=False)
