"""Parsing e triagem barata de email — a peça nova que o duquexpress não tem.

Implementa duas das três regras de ouro do agente:
- "nunca gaste à toa": `eh_pedido_candidato` filtra no-reply/bulk/vazio ANTES do LLM.
- "nunca duplique": `chave_idempotencia` deriva uma chave estável (Message-ID ou
  hash de conteúdo) — a unicidade final mora no UNIQUE do banco.

Referência: skill email-ingestion-imap.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

# Remetentes automáticos que nunca são pedido (skip determinístico, sem custo).
_SKIP_SENDERS = ("no-reply@", "noreply@", "mailer-daemon@", "postmaster@", "donotreply@")

# Marcadores de início de citação/thread — cortamos o histórico antes do LLM.
_QUOTE_MARKERS = (
    re.compile(r"^On .+ wrote:$", re.MULTILINE),
    re.compile(r"^-----\s*Original Message\s*-----", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^_{5,}$", re.MULTILINE),
    re.compile(r"^Em .+ escreveu:$", re.MULTILINE),  # PT-BR
    re.compile(r"^De:\s.+$", re.MULTILINE),  # bloco de forward Outlook PT
)

# Início de bloco de assinatura (corta dali pra baixo).
_SIGNATURE_MARKER = re.compile(r"^--\s*$", re.MULTILINE)

# Bloco de forward do Gmail/Outlook — guarda o From: original do solicitante.
_FORWARDED_BLOCK = re.compile(
    r"-{5,}\s*(?:Forwarded message|Mensagem encaminhada)\s*-{5,}", re.IGNORECASE
)
_FROM_IN_BODY = re.compile(
    r"^(?:From|De):\s*.*?<?([\w.+-]+@[\w.-]+\.\w+)>?", re.MULTILINE | re.IGNORECASE
)


@dataclass(frozen=True)
class EmailNormalizado:
    """Email já limpo e pronto pra decidir: vira rascunho ou não."""

    message_id: str | None
    remetente_email: str | None
    remetente_nome: str | None
    assunto: str
    corpo_limpo: str       # topo da mensagem, sem thread/assinatura, truncado
    corpo_cru: str         # corpo + headers relevantes, pra auditoria (emailCru)
    tem_anexo: bool
    headers: dict[str, str]


def eh_pedido_candidato(email: EmailNormalizado) -> tuple[bool, str]:
    """Filtro barato ANTES do LLM. Retorna (passa, motivo_se_nao).

    Espelha o skip do duque: o que não passa é marcado SEEN e logado, nunca
    vira rascunho nem gasta token.
    """
    remetente = (email.remetente_email or "").lower()
    if any(remetente.startswith(s) or s.rstrip("@") in remetente for s in _SKIP_SENDERS):
        return False, "remetente automático (no-reply/daemon)"

    h = {k.lower(): (v or "").lower() for k, v in email.headers.items()}
    if h.get("auto-submitted", "").startswith("auto"):
        return False, "Auto-Submitted (autoresposta)"
    if h.get("precedence") in ("bulk", "list", "junk"):
        return False, "Precedence bulk/list (newsletter)"
    if "list-id" in h:
        return False, "List-Id presente (lista de distribuição)"

    if not email.assunto.strip() and not email.corpo_limpo.strip():
        return False, "assunto e corpo vazios"

    return True, ""


def limpar_corpo(texto: str, *, max_chars: int) -> str:
    """Corta thread e assinatura, normaliza espaços e trunca.

    Manda pro LLM só o topo (a mensagem nova) — reduz tokens e ruído.
    """
    if not texto:
        return ""
    topo = texto

    # 1. Corta no primeiro marcador de citação/thread.
    primeiro_corte = len(topo)
    for marker in _QUOTE_MARKERS:
        m = marker.search(topo)
        if m and m.start() < primeiro_corte:
            primeiro_corte = m.start()
    topo = topo[:primeiro_corte]

    # 2. Corta a assinatura (bloco após '--').
    sig = _SIGNATURE_MARKER.search(topo)
    if sig:
        topo = topo[: sig.start()]

    # 3. Normaliza linhas em branco repetidas e trunca.
    topo = re.sub(r"\n{3,}", "\n\n", topo).strip()
    return topo[:max_chars]


def remetente_real(email: EmailNormalizado) -> tuple[str | None, str | None]:
    """Resgata o remetente original quando o From: é a caixa de forward.

    Defesa em profundidade (Plano B / forward manual): se o From: vier como a
    própria caixa do agente, o solicitante real está no Reply-To, no
    X-Forwarded-For, ou no bloco "Forwarded message" do corpo.
    """
    from_email = (email.remetente_email or "").lower()
    caixa_forward = from_email and ("agente_ho@" in from_email)
    if not caixa_forward:
        return email.remetente_email, email.remetente_nome

    h = {k.lower(): v for k, v in email.headers.items()}
    reply_to = h.get("reply-to")
    if reply_to:
        m = re.search(r"([\w.+-]+@[\w.-]+\.\w+)", reply_to)
        if m:
            return m.group(1), None
    fwd_for = h.get("x-forwarded-for")
    if fwd_for:
        m = re.search(r"([\w.+-]+@[\w.-]+\.\w+)", fwd_for)
        if m:
            return m.group(1), None
    # Último recurso: From: dentro do bloco "Forwarded message" do corpo.
    bloco = _FORWARDED_BLOCK.search(email.corpo_cru)
    trecho = email.corpo_cru[bloco.start():] if bloco else email.corpo_cru
    m = _FROM_IN_BODY.search(trecho)
    if m:
        return m.group(1), None
    return email.remetente_email, email.remetente_nome


def chave_idempotencia(email: EmailNormalizado) -> str:
    """Chave estável de dedupe. NUNCA nula.

    Usa Message-ID se confiável (não é a caixa de forward); senão, hash de
    conteúdo (remetente + assunto + corpo normalizado), estável entre 2 forwards
    do mesmo email. A unicidade autoritativa é o UNIQUE no banco.
    """
    mid = (email.message_id or "").strip()
    from_email = (email.remetente_email or "").lower()
    mid_confiavel = bool(mid) and "agente_ho@" not in from_email
    if mid_confiavel:
        return mid

    base = "|".join(
        [
            (email.remetente_email or "").lower(),
            email.assunto.strip().lower(),
            re.sub(r"\s+", " ", email.corpo_limpo).strip().lower(),
        ]
    )
    digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:32]
    return f"contenthash:{digest}"
