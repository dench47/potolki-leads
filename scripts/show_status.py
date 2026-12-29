#!/usr/bin/env python3
"""Show lead counts and leads waiting for Trello/notification sync (no secrets printed)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.store import LeadStore  # noqa: E402


def main() -> int:
    settings = get_settings()
    store = LeadStore(settings.database_path)
    try:
        pending = store.list_pending_leads()
        print(f"База: {settings.database_path}")
        print(f"Заявок всего: {store.count_leads()}")
        print(f"Ждут синхронизации: {len(pending)}")
        for lead in pending:
            unsynced = len(store.list_unsynced_messages(lead.id))
            print(
                f"  {lead.id} source={lead.source} status={lead.status} "
                f"card={lead.trello_card_id or '-'} notified={lead.notified} "
                f"unsynced_messages={unsynced}"
            )
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
