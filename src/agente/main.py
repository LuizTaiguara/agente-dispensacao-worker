"""Entrypoint do worker — loop de poll (ou run-once para cron externo).

Uso:
    python -m agente.main          # loop contínuo (poll a cada POLL_INTERVAL_SECONDS)
    RUN_ONCE=true python -m agente.main   # um ciclo e sai (cron/fly machines)
"""

from __future__ import annotations

import asyncio

import structlog

from agente.config import settings
from agente.imap_mailbox import ImapMailbox
from agente.ingestion import rodar_ciclo

log = structlog.get_logger()


async def _um_ciclo() -> None:
    """Abre a caixa, roda um ciclo, fecha. Erros de conexão são logados, não fatais."""
    try:
        with ImapMailbox() as mailbox:
            await rodar_ciclo(mailbox)
    except Exception as exc:  # conexão IMAP caiu, login falhou, etc.
        log.error("worker.ciclo_falhou", erro=str(exc), tipo=type(exc).__name__)


async def main() -> None:
    log.info(
        "worker.start",
        imap_user=settings.imap_user,
        backend=settings.backend_base_url,
        run_once=settings.run_once,
        poll_s=settings.poll_interval_seconds,
    )
    if not settings.imap_pass or not settings.agente_token:
        log.warning(
            "worker.config_incompleta",
            tem_imap_pass=bool(settings.imap_pass),
            tem_agente_token=bool(settings.agente_token),
            dica="preencha .env (IMAP_PASS, AGENTE_TOKEN) — ver .env.example",
        )

    if settings.run_once:
        await _um_ciclo()
        return

    while True:
        await _um_ciclo()
        await asyncio.sleep(settings.poll_interval_seconds)


def run() -> None:
    """Entry-point síncrono (project.scripts)."""
    asyncio.run(main())


if __name__ == "__main__":
    run()
