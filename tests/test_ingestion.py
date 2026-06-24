"""Testes do loop de ingestão — mailbox fake + LLM/backend stubbados.

Valida o invariante central: SÓ marca SEEN no sucesso; falha de backend deixa
o email UNSEEN pro próximo poll; skip marca SEEN sem virar rascunho.
"""

import pytest

from agente import backend_client, ingestion
from agente.backend_client import ResultadoEnvio
from agente.email_parsing import EmailNormalizado
from agente.llm import Solicitacao


def _email(**kw) -> EmailNormalizado:
    base = dict(
        message_id="<m1@ufpe.br>",
        remetente_email="ceo.ccs@ufpe.br",
        remetente_nome="CEO",
        assunto="Pedido",
        corpo_limpo="2 caixas de luva M",
        corpo_cru="From: ceo.ccs@ufpe.br\n\n2 caixas de luva M",
        tem_anexo=False,
        headers={},
    )
    base.update(kw)
    return EmailNormalizado(**base)


class FakeMailbox:
    def __init__(self, emails):
        self._emails = emails
        self.marcados: list[str] = []

    def buscar_nao_lidos(self, limite):
        return self._emails[:limite]

    def marcar_lido(self, uid):
        self.marcados.append(uid)


@pytest.fixture(autouse=True)
def _reset_estado(monkeypatch):
    ingestion._vistos_no_processo.clear()
    # LLM sempre devolve uma solicitação simples, sem chamar OpenRouter.
    async def fake_extrair(corpo, assunto, **kw):
        return Solicitacao(confianca_geral=0.9, justificativa="teste")
    monkeypatch.setattr(ingestion, "extrair", fake_extrair)
    yield


@pytest.mark.asyncio
async def test_email_valido_vira_rascunho_e_marca_seen(monkeypatch):
    async def fake_envio(**kw):
        return ResultadoEnvio(ok=True, status=201, ja_existia=False)
    monkeypatch.setattr(backend_client, "enviar_rascunho", fake_envio)

    mb = FakeMailbox([("uid1", _email())])
    c = await ingestion.rodar_ciclo(mb)
    assert c["rascunhos"] == 1
    assert mb.marcados == ["uid1"]


@pytest.mark.asyncio
async def test_falha_de_backend_nao_marca_seen(monkeypatch):
    async def fake_envio(**kw):
        return ResultadoEnvio(ok=False, status=500, ja_existia=False)
    monkeypatch.setattr(backend_client, "enviar_rascunho", fake_envio)

    mb = FakeMailbox([("uid1", _email())])
    c = await ingestion.rodar_ciclo(mb)
    assert c["falhas"] == 1
    assert mb.marcados == []  # CRÍTICO: reprocessa no próximo poll


@pytest.mark.asyncio
async def test_no_reply_e_pulado_mas_marca_seen(monkeypatch):
    async def fake_envio(**kw):
        raise AssertionError("não deveria chamar o backend para um skip")
    monkeypatch.setattr(backend_client, "enviar_rascunho", fake_envio)

    mb = FakeMailbox([("uid1", _email(remetente_email="no-reply@x.com"))])
    c = await ingestion.rodar_ciclo(mb)
    assert mb.marcados == ["uid1"]  # skip deliberado marca SEEN
    assert c["rascunhos"] == 1      # contabilizado como tratado


@pytest.mark.asyncio
async def test_dedupe_no_processo_nao_reenvia(monkeypatch):
    chamadas = {"n": 0}
    async def fake_envio(**kw):
        chamadas["n"] += 1
        return ResultadoEnvio(ok=True, status=201, ja_existia=False)
    monkeypatch.setattr(backend_client, "enviar_rascunho", fake_envio)

    # mesmo message_id duas vezes
    mb = FakeMailbox([("uid1", _email()), ("uid2", _email())])
    await ingestion.rodar_ciclo(mb)
    assert chamadas["n"] == 1            # só enviou uma vez
    assert mb.marcados == ["uid1", "uid2"]  # ambos marcados (2º via dedupe)
