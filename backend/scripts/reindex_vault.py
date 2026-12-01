"""Пересборка индекса vault из .md-файлов.

Запуск из каталога backend/:

    python scripts/reindex_vault.py          # досверить индекс с диском
    python scripts/reindex_vault.py --full   # очистить и собрать заново

Файлы в VAULT_DIR — источник истины. Остановите процесс Vault перед запуском.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


async def reindex(full: bool) -> dict[str, int]:
    from database import engine
    from vault.service import VaultService

    service = VaultService()
    try:
        await service.start()
        return await service.reconcile(full=full)
    finally:
        await service.stop()
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Пересборка индекса vault из файлов")
    parser.add_argument("--full", action="store_true", help="очистить индекс и собрать заново")
    args = parser.parse_args()
    try:
        stats = asyncio.run(reindex(args.full))
    except BlockingIOError:
        parser.exit(1, "Vault занят. Остановите обслуживающий процесс перед пересборкой.\n")
    print(
        f"vault: файлов {stats['total']}, проиндексировано {stats['indexed']}, "
        f"убрано {stats['removed']}, ошибок {stats['errors']}"
    )


if __name__ == "__main__":
    main()
