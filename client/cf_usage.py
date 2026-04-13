"""
Проверка потребления ресурсов Cloudflare относительно лимитов Free-плана.
Workers-аналитика — через GraphQL API, KV — оценка по логике Worker'а.

Требует переменные окружения:
  CLOUDFLARE_ACCOUNT_ID — из URL дашборда: dash.cloudflare.com/<account_id>
  CLOUDFLARE_API_TOKEN  — создать на dash.cloudflare.com/profile/api-tokens
                          (шаблон "Read All Resources" или пермишен Account Analytics)
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone

import httpx

CF_API = "https://api.cloudflare.com/client/v4"
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.db")

# Лимиты Free-плана
FREE_LIMITS = {
    "workers_requests":  100_000,  # запросов в день
    "kv_reads":          100_000,  # чтений в день
    "kv_writes":           1_000,  # записей в день
    "kv_deletes":          1_000,  # удалений в день
    "kv_lists":            1_000,  # list-операций в день
    "kv_storage_bytes": 1_073_741_824,  # 1 ГБ хранилища
}


def check_env():
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    api_token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    missing = []
    if not account_id:
        missing.append("CLOUDFLARE_ACCOUNT_ID")
    if not api_token:
        missing.append("CLOUDFLARE_API_TOKEN")
    if missing:
        print(f"Ошибка: не заданы переменные: {', '.join(missing)}")
        print("Добавь их в .env (подробности в .env.example)")
        sys.exit(1)
    return account_id, api_token


def bar(used: int, limit: int, width: int = 30) -> str:
    """Рисуем прогресс-бар."""
    pct = min(used / limit, 1.0) if limit > 0 else 0
    filled = int(width * pct)
    empty = width - filled
    marker = "!" if pct >= 0.8 else "#"
    return f"[{marker * filled}{'.' * empty}] {used:,}/{limit:,} ({pct:.1%})"


def query_workers_analytics(client: httpx.Client, account_id: str, today: str) -> dict:
    """Запрос аналитики Workers через GraphQL."""
    query = """
    query {{
      viewer {{
        accounts(filter: {{accountTag: "{account_id}"}}) {{
          workersInvocationsAdaptive(
            filter: {{date_geq: "{today}", date_leq: "{today}"}},
            limit: 100
          ) {{
            sum {{
              requests
              subrequests
            }}
            dimensions {{
              scriptName
            }}
          }}
        }}
      }}
    }}
    """.format(account_id=account_id, today=today)

    resp = client.post(
        f"{CF_API}/graphql",
        json={"query": query},
    )
    resp.raise_for_status()
    return resp.json()


def estimate_kv_from_db() -> dict:
    """
    Оценка KV-операций за сегодня по записям в state.db.
    Логика Worker'а:
      - POST /webhook: 1 KV write
      - GET /pickup:   1 KV list + N KV reads (N = кол-во ключей)
      - POST /ack:     N KV deletes
    """
    if not os.path.exists(DB_PATH):
        return {}

    conn = sqlite3.connect(DB_PATH)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Сколько апдейтов обработано сегодня
    row = conn.execute(
        "SELECT COUNT(*) FROM processed_updates WHERE processed_at LIKE ?",
        (f"{today}%",),
    ).fetchone()
    processed_today = row[0] if row else 0
    conn.close()

    if processed_today == 0:
        return {}

    # Каждый обработанный апдейт = 1 write (webhook) + 1 read (pickup) + 1 delete (ack)
    # Плюс list-операции: примерно 1 list на каждый вызов pickup
    # Грубая оценка: pickup вызывается ~1 раз на N апдейтов
    return {
        "writes": processed_today,     # webhook пишет каждый апдейт
        "reads": processed_today,      # pickup читает каждый
        "deletes": processed_today,    # ack удаляет каждый
        "lists": max(1, processed_today // 10),  # ~1 list на пачку
    }


def main():
    account_id, api_token = check_env()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    headers = {"Authorization": f"Bearer {api_token}"}
    client = httpx.Client(headers=headers, timeout=15)

    print(f"=== Cloudflare Free Plan — потребление за {today} ===\n")

    # --- Workers запросы (точные данные из GraphQL) ---
    total_requests = 0
    try:
        w_data = query_workers_analytics(client, account_id, today)
        viewer = w_data.get("data", {}).get("viewer") or {}
        accounts = viewer.get("accounts") or []
        invocations = accounts[0].get("workersInvocationsAdaptive", []) if accounts else []
        total_requests = sum(item.get("sum", {}).get("requests", 0) for item in invocations)

        print("Workers запросы (дневной лимит):")
        print(f"  {bar(total_requests, FREE_LIMITS['workers_requests'])}")

        for item in invocations:
            name = item.get("dimensions", {}).get("scriptName", "unknown")
            reqs = item.get("sum", {}).get("requests", 0)
            if reqs > 0:
                print(f"    {name}: {reqs:,}")
    except Exception as exc:
        print(f"Workers аналитика: ошибка — {exc}")

    print()

    # --- KV операции (оценка по state.db) ---
    est = estimate_kv_from_db()
    if est:
        print("KV операции (оценка по state.db, дневные лимиты):")
        print(f"  reads:   {bar(est['reads'], FREE_LIMITS['kv_reads'])}")
        print(f"  writes:  {bar(est['writes'], FREE_LIMITS['kv_writes'])}")
        print(f"  deletes: {bar(est['deletes'], FREE_LIMITS['kv_deletes'])}")
        print(f"  lists:   {bar(est['lists'], FREE_LIMITS['kv_lists'])}")
    else:
        print("KV операции:")
        print("  Нет обработанных апдейтов за сегодня (или state.db не найдена)")

    print()

    # --- Запас до лимита ---
    if total_requests > 0 or est:
        writes = est.get("writes", 0)
        remaining_writes = FREE_LIMITS["kv_writes"] - writes
        remaining_reqs = FREE_LIMITS["workers_requests"] - total_requests
        # Ботлнек — KV writes (1000/день), т.к. каждое сообщение = 1 write
        print(f"Запас: ещё ~{remaining_writes:,} сообщений до лимита KV writes, "
              f"~{remaining_reqs:,} до лимита Workers requests")

    print()
    client.close()


if __name__ == "__main__":
    main()
