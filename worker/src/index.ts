interface Env {
  UPDATES: KVNamespace;
  TELEGRAM_WEBHOOK_SECRET: string;
  PICKUP_TOKEN: string;
}

interface TelegramUpdate {
  update_id: number;
  message?: {
    message_id: number;
    from?: { id: number; first_name?: string };
    chat: { id: number };
    text?: string;
  };
}

interface AckRequest {
  keys: string[];
}

interface PickupEntry {
  key: string;
  value: TelegramUpdate;
}

// Формат ключа: update_id с ведущими нулями для правильной сортировки при list()
function makeKey(updateId: number): string {
  return `update:${String(updateId).padStart(15, "0")}`;
}

function unauthorized(): Response {
  return new Response("Unauthorized", { status: 401 });
}

function badRequest(msg: string): Response {
  return new Response(msg, { status: 400 });
}

// Проверка Bearer-токена для /pickup и /ack
function checkBearer(request: Request, env: Env): boolean {
  const header = request.headers.get("Authorization");
  if (!header) return false;
  const token = header.replace(/^Bearer\s+/i, "");
  return token === env.PICKUP_TOKEN;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);

    // POST /webhook — принять апдейт от Telegram
    if (request.method === "POST" && url.pathname === "/webhook") {
      const secret = request.headers.get("x-telegram-bot-api-secret-token");
      if (secret !== env.TELEGRAM_WEBHOOK_SECRET) {
        return unauthorized();
      }

      let update: TelegramUpdate;
      try {
        update = await request.json<TelegramUpdate>();
      } catch {
        return badRequest("Invalid JSON");
      }

      if (!update.update_id) {
        return badRequest("Missing update_id");
      }

      const key = makeKey(update.update_id);
      await env.UPDATES.put(key, JSON.stringify(update));

      return new Response("ok", { status: 200 });
    }

    // GET /pickup — отдать все накопленные апдейты
    if (request.method === "GET" && url.pathname === "/pickup") {
      if (!checkBearer(request, env)) {
        return unauthorized();
      }

      const listed = await env.UPDATES.list({ prefix: "update:" });
      const updates: PickupEntry[] = [];

      for (const key of listed.keys) {
        const raw = await env.UPDATES.get(key.name);
        if (raw !== null) {
          updates.push({ key: key.name, value: JSON.parse(raw) });
        }
      }

      return new Response(JSON.stringify({ updates }), {
        headers: { "Content-Type": "application/json" },
      });
    }

    // POST /ack — подтвердить обработку апдейтов
    if (request.method === "POST" && url.pathname === "/ack") {
      if (!checkBearer(request, env)) {
        return unauthorized();
      }

      let body: AckRequest;
      try {
        body = await request.json<AckRequest>();
      } catch {
        return badRequest("Invalid JSON");
      }

      if (!Array.isArray(body.keys)) {
        return badRequest("keys must be an array");
      }

      await Promise.all(body.keys.map((k) => env.UPDATES.delete(k)));

      return new Response(JSON.stringify({ deleted: body.keys.length }), {
        headers: { "Content-Type": "application/json" },
      });
    }

    return new Response("Not Found", { status: 404 });
  },
};
