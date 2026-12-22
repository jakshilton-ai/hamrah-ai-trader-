import { DurableObject } from "cloudflare:workers";

const ALLOWED = new Map([
  ["GET /health", 6000],
  ["POST /ollama/chat", 145000],
  ["POST /kronos/forecast", 145000],
  ["POST /market/select", 100000],
]);
const encoder = new TextEncoder();

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

function bearerToken(value) {
  if (!value || !value.startsWith("Bearer ")) return null;
  const token = value.slice(7).trim();
  return token.length >= 24 && token.length <= 4096 ? token : null;
}

async function hmacHex(token, message) {
  const key = await crypto.subtle.importKey(
    "raw", encoder.encode(token), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]
  );
  const signature = new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(message)));
  return Array.from(signature, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function constantTimeEqual(left, right) {
  if (typeof left !== "string" || typeof right !== "string" || left.length !== right.length) return false;
  let diff = 0;
  for (let i = 0; i < left.length; i++) diff |= left.charCodeAt(i) ^ right.charCodeAt(i);
  return diff === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const key = `${request.method} ${url.pathname}`;

    if (url.pathname === "/") {
      return json({ service: "HAMRAH secure worker bridge", status: "ready", live_trading: false });
    }
    if (url.pathname !== "/relay" && !ALLOWED.has(key)) {
      return json({ error: "Not found" }, 404);
    }
    if (url.pathname !== "/relay" && !bearerToken(request.headers.get("authorization"))) {
      return json({ error: "Unauthorized" }, 401);
    }
    if (url.pathname === "/relay" && request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
      return json({ error: "WebSocket upgrade required" }, 426);
    }

    const id = env.RELAY.idFromName("hamrah-local-worker");
    return env.RELAY.get(id).fetch(request);
  },
};

export class RelayDurableObject extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.pendingChallenges = new Map();
    this.pendingRequests = new Map();
  }

  async fetch(request) {
    const url = new URL(request.url);

    if (url.pathname === "/relay") {
      if (request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
        return json({ error: "WebSocket upgrade required" }, 426);
      }
      const pair = new WebSocketPair();
      const client = pair[0];
      const server = pair[1];
      this.ctx.acceptWebSocket(server);
      server.serializeAttachment({ role: "hamrah-relay", connectedAt: Date.now() });
      return new Response(null, { status: 101, webSocket: client });
    }

    const token = bearerToken(request.headers.get("authorization"));
    if (!token) return json({ error: "Unauthorized" }, 401);
    const timeoutMs = ALLOWED.get(`${request.method} ${url.pathname}`);
    if (!timeoutMs) return json({ error: "Not found" }, 404);

    let body = "";
    if (request.method !== "GET") {
      body = await request.text();
      if (encoder.encode(body).byteLength > 1_000_000) {
        return json({ error: "Request body too large" }, 413);
      }
    }

    const socket = await this.authenticateRelay(token);
    if (!socket) return json({ error: "Local HAMRAH worker is offline or authentication failed" }, 503);

    const id = crypto.randomUUID();
    const resultPromise = new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingRequests.delete(id);
        reject(new Error("Local worker response timed out"));
      }, timeoutMs);
      this.pendingRequests.set(id, {
        socket,
        resolve: (value) => { clearTimeout(timer); resolve(value); },
        reject: (error) => { clearTimeout(timer); reject(error); },
      });
    });

    try {
      socket.send(JSON.stringify({
        type: "request",
        id,
        method: request.method,
        path: url.pathname,
        body,
      }));
      const result = await resultPromise;
      const status = Number.isInteger(result.status) && result.status >= 100 && result.status <= 599
        ? result.status : 502;
      const contentType = typeof result.content_type === "string"
        ? result.content_type : "application/json; charset=utf-8";
      return new Response(typeof result.body === "string" ? result.body : "{}", {
        status,
        headers: { "content-type": contentType, "cache-control": "no-store" },
      });
    } catch (error) {
      return json({ error: String(error?.message || "Bridge request failed").slice(0, 180) }, 504);
    } finally {
      this.pendingRequests.delete(id);
    }
  }

  async authenticateRelay(token) {
    const sockets = this.ctx.getWebSockets().filter((socket) => socket.readyState === WebSocket.OPEN);
    if (sockets.length === 0) return null;

    const id = crypto.randomUUID();
    const nonce = crypto.randomUUID() + crypto.randomUUID();
    const socketPromise = new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.pendingChallenges.delete(id);
        resolve(null);
      }, 2500);
      this.pendingChallenges.set(id, {
        nonce,
        token,
        resolve: (socket) => {
          clearTimeout(timer);
          this.pendingChallenges.delete(id);
          resolve(socket);
        },
      });
    });

    const message = JSON.stringify({ type: "challenge", id, nonce });
    for (const socket of sockets) {
      try { socket.send(message); } catch { /* try other connected relays */ }
    }
    return await socketPromise;
  }

  async webSocketMessage(socket, rawMessage) {
    let message;
    try {
      message = JSON.parse(typeof rawMessage === "string" ? rawMessage : new TextDecoder().decode(rawMessage));
    } catch {
      return;
    }

    if (message?.type === "challenge_response" && typeof message.id === "string") {
      const pending = this.pendingChallenges.get(message.id);
      if (!pending) return;
      try {
        const expected = await hmacHex(pending.token, pending.nonce);
        if (constantTimeEqual(expected, message.proof)) pending.resolve(socket);
      } catch { /* reject malformed proof */ }
      return;
    }

    if (message?.type === "response" && typeof message.id === "string") {
      const pending = this.pendingRequests.get(message.id);
      if (pending && pending.socket === socket) pending.resolve(message);
    }
  }

  webSocketClose(socket) {
    for (const [id, pending] of this.pendingRequests) {
      if (pending.socket === socket) {
        pending.reject(new Error("Local relay disconnected"));
        this.pendingRequests.delete(id);
      }
    }
  }

  webSocketError(socket) {
    this.webSocketClose(socket);
  }
}
