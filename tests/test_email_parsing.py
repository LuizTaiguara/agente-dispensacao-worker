"""Testes da camada de parsing/skip/idempotência — lógica pura, sem IMAP/LLM."""

from agente.email_parsing import (
    EmailNormalizado,
    chave_idempotencia,
    eh_pedido_candidato,
    limpar_corpo,
    remetente_real,
)


def _email(**kw) -> EmailNormalizado:
    base = dict(
        message_id="<abc@ufpe.br>",
        remetente_email="ceo.ccs@ufpe.br",
        remetente_nome="CEO CCS",
        assunto="Pedido de material",
        corpo_limpo="Preciso de 2 caixas de luva M.",
        corpo_cru="From: ceo.ccs@ufpe.br\n\nPreciso de 2 caixas de luva M.",
        tem_anexo=False,
        headers={},
    )
    base.update(kw)
    return EmailNormalizado(**base)


class TestSkipFilter:
    def test_pedido_normal_passa(self):
        ok, _ = eh_pedido_candidato(_email())
        assert ok

    def test_no_reply_e_pulado(self):
        ok, motivo = eh_pedido_candidato(_email(remetente_email="no-reply@gmail.com"))
        assert not ok and "automático" in motivo

    def test_list_id_e_pulado(self):
        ok, motivo = eh_pedido_candidato(_email(headers={"List-Id": "<news.x>"}))
        assert not ok and "List-Id" in motivo

    def test_precedence_bulk_e_pulado(self):
        ok, _ = eh_pedido_candidato(_email(headers={"Precedence": "bulk"}))
        assert not ok

    def test_assunto_e_corpo_vazios_pula(self):
        ok, motivo = eh_pedido_candidato(_email(assunto="  ", corpo_limpo=""))
        assert not ok and "vazios" in motivo


class TestLimparCorpo:
    def test_corta_thread_em_on_wrote(self):
        corpo = "Mensagem nova.\n\nOn Mon, X wrote:\n> citação antiga"
        assert "citação antiga" not in limpar_corpo(corpo, max_chars=1000)
        assert "Mensagem nova." in limpar_corpo(corpo, max_chars=1000)

    def test_corta_assinatura(self):
        corpo = "Peço 3 gazes.\n--\nFulano\nTelefone 1234"
        out = limpar_corpo(corpo, max_chars=1000)
        assert "Peço 3 gazes." in out and "Telefone" not in out

    def test_trunca_no_limite(self):
        assert len(limpar_corpo("x" * 5000, max_chars=100)) == 100

    def test_corpo_vazio(self):
        assert limpar_corpo("", max_chars=100) == ""


class TestIdempotencia:
    def test_usa_message_id_quando_confiavel(self):
        assert chave_idempotencia(_email()) == "<abc@ufpe.br>"

    def test_cai_para_hash_quando_caixa_de_forward(self):
        e = _email(remetente_email="agente_ho@gmail.com")
        chave = chave_idempotencia(e)
        assert chave.startswith("contenthash:")

    def test_hash_estavel_para_mesmo_conteudo(self):
        e1 = _email(remetente_email="agente_ho@gmail.com", message_id="<f1@gmail>")
        e2 = _email(remetente_email="agente_ho@gmail.com", message_id="<f2@gmail>")
        assert chave_idempotencia(e1) == chave_idempotencia(e2)

    def test_chave_nunca_nula(self):
        e = _email(message_id=None, remetente_email="agente_ho@gmail.com")
        assert chave_idempotencia(e)


class TestRemetenteReal:
    def test_from_normal_passa_direto(self):
        assert remetente_real(_email()) == ("ceo.ccs@ufpe.br", "CEO CCS")

    def test_resgata_de_reply_to_no_forward(self):
        e = _email(
            remetente_email="agente_ho@gmail.com",
            headers={"Reply-To": "Maria <maria@ufpe.br>"},
        )
        assert remetente_real(e)[0] == "maria@ufpe.br"

    def test_resgata_do_corpo_forwarded(self):
        e = _email(
            remetente_email="agente_ho@gmail.com",
            headers={},
            corpo_cru="---------- Forwarded message ----------\nFrom: joao@ufpe.br\n",
        )
        assert remetente_real(e)[0] == "joao@ufpe.br"
