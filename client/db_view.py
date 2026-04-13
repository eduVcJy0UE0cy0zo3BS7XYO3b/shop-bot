"""
Просмотр содержимого state.db — обработанные апдейты и клиенты.
"""

import os
import sqlite3
import sys

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.db")


def main():
    if not os.path.exists(DB_PATH):
        print(f"База {DB_PATH} не найдена. Запусти shop.py хотя бы раз.")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # --- Клиенты ---
    clients = conn.execute(
        "SELECT chat_id, first_seen, notes FROM clients ORDER BY first_seen"
    ).fetchall()

    print(f"=== Клиенты ({len(clients)}) ===")
    if clients:
        # Ширина колонок
        print(f"  {'chat_id':<15} {'first_seen':<22} {'notes'}")
        print(f"  {'-'*15} {'-'*22} {'-'*20}")
        for c in clients:
            print(f"  {c['chat_id']:<15} {c['first_seen']:<22} {c['notes']}")
    else:
        print("  (пусто)")

    print()

    # --- Обработанные апдейты ---
    total = conn.execute("SELECT COUNT(*) FROM processed_updates").fetchone()[0]
    recent = conn.execute(
        "SELECT update_id, processed_at FROM processed_updates "
        "ORDER BY update_id DESC LIMIT 20"
    ).fetchall()

    print(f"=== Обработанные апдейты (всего {total}, последние {len(recent)}) ===")
    if recent:
        print(f"  {'update_id':<15} {'processed_at'}")
        print(f"  {'-'*15} {'-'*25}")
        for u in recent:
            print(f"  {u['update_id']:<15} {u['processed_at']}")
    else:
        print("  (пусто)")

    print()
    conn.close()


if __name__ == "__main__":
    main()
