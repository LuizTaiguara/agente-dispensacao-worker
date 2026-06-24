"""Implementação concreta do MailboxReader com imap-tools.

Encapsula a conexão IMAP e converte cada mensagem para EmailNormalizado.
CRÍTICO: fetch com mark_seen=False — nada vira SEEN na leitura; só `marcar_lido`
(chamado pelo loop após sucesso) marca \\Seen.
"""

from __future__ import annotations

import structlog
from imap_tools import AND, MailBox

from agente.config import settings
from agente.email_parsing import EmailNormalizado, limpar_corpo

log = structlog.get_logger()


def _corpo_de(msg) -> str:
    """Prefere texto plano; se vazio, deriva do HTML (strip básico de tags)."""
    if msg.text and msg.text.strip():
        return msg.text
    if msg.html:
        import re

        return re.sub(r"<[^>]+>", " ", msg.html)
    return ""


def _normalizar(msg) -> EmailNormalizado:
    corpo = _corpo_de(msg)
    corpo_limpo = limpar_corpo(corpo, max_chars=settings.body_max_chars)
    headers = {k: (v[0] if isinstance(v, (list, tuple)) and v else v)
               for k, v in (msg.headers or {}).items()}
    # Corpo cru pra auditoria: headers-chave + corpo (sem truncar — é o registro).
    cru_headers = "\n".join(
        f"{h}: {headers.get(h.lower(), '')}"
        for h in ("From", "To", "Subject", "Date", "Message-ID", "Reply-To")
    )
    corpo_cru = f"{cru_headers}\n\n{corpo}"
    return EmailNormalizado(
        message_id=(msg.headers.get("message-id", [None])[0]
                    if msg.headers else None) or getattr(msg, "uid", None),
        remetente_email=msg.from_,
        remetente_nome=(msg.from_values.name if msg.from_values else None),
        assunto=msg.subject or "",
        corpo_limpo=corpo_limpo,
        corpo_cru=corpo_cru,
        tem_anexo=bool(msg.attachments),
        headers={k: (v or "") for k, v in headers.items()},
    )


class ImapMailbox:
    """MailboxReader real. Abre/fecha a conexão a cada ciclo (poll esparso)."""

    def __init__(self) -> None:
        self._mb: MailBox | None = None

    def __enter__(self) -> "ImapMailbox":
        self._mb = MailBox(settings.imap_host).login(
            settings.imap_user, settings.imap_pass, initial_folder=settings.imap_folder
        )
        return self

    def __exit__(self, *exc) -> None:
        if self._mb is not None:
            self._mb.logout()
            self._mb = None

    def buscar_nao_lidos(self, limite: int) -> list[tuple[str, EmailNormalizado]]:
        assert self._mb is not None, "use dentro do context manager"
        out: list[tuple[str, EmailNormalizado]] = []
        for msg in self._mb.fetch(AND(seen=False), mark_seen=False, bulk=False, limit=limite):
            out.append((msg.uid, _normalizar(msg)))
        return out

    def marcar_lido(self, uid: str) -> None:
        assert self._mb is not None, "use dentro do context manager"
        self._mb.flag(uid, "\\Seen", True)
