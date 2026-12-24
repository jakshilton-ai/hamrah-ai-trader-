import { DurableObject } from "cloudflare:workers";

const ALLOWED = new Set(["/health", "/ollama/chat", "/kronos/forecast", "/market/select"]);

function authorized(request, secret) {
  const supplied = request.headers.get("Authorization") || "";
  const expected = `Bearer ${secret || ""}`;
  if (!secret || supplied.length !== expected.length) return false;
  let mismatch = 0;
  for (let i = 0; i < expected.length; i++) mismatch |= supplied.charCodeAt(i) ^ expected.charCodeAt(i);
  return mismatch === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/" && request.method === "GET") {
      return Response.json({ service: "HAMRAH Cloudflare Bridge", status: "ready", live_trading: false });
    }
    if (!authorized(request, env.HAMRAH_BRIDGE_AUTH_TOKEN)) {
      return Response.json({ error: "Unauthorized" }, { status: 401 });
    }

    const bridge = env.HAMRAH_BRIDGE.getByName("hamrah-primary");
    if (url.pathname === "/connect") {
      if (request.method !== "GET" || request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
        return new Response("WebSocket upgrade required", { status: 426 });
      }
      return bridge.fetch(request);
    }

    if (!ALLOWED.has(url.pathname)) {
      return Response.json({ error: "Unsupported endpoint" }, { status: 404 });
    }
    if ((url.pathname === "/health" && request.method !== "GET") ||
        (url.pathname !== "/health" && request.method !== "POST")) {
      return Response.json({ error: "Method not allowed" }, { status: 405 });
    }

    let payload = null;
    if (request.method === "POST") {
      try {
        payload = await request.json();
      } catch {
        return Response.json({ error: "Invalid JSON body" }, { status: 400 });
      }
    }

    const dispatch = new Request("https://hamrah-bridge.internal/dispatch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: url.pathname, method: request.method, payload })
    });
    return bridge.fetch(dispatch);
  }
};

export class HamrahBridge extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.pending = new Map();
    this.ctx.setWebSocketAutoResponse(
      new WebSocketRequestResponsePair("ping", "pong")
    );
  }

  async fetch(request) {
    const url = new URL(request.url);
    if (url.pathname === "/connect") {
      if (request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
        return new Response("WebSocket upgrade required", { status: 426 });
      }
      for (const oldSocket of this.ctx.getWebSockets("relay")) {
        try { oldSocket.close(1012, "Replaced by a newer relay connection"); } catch {}
      }
      const pair = new WebSocketPair();
      const [client, server] = Object.values(pair);
      this.ctx.acceptWebSocket(server, ["relay"]);
      server.serializeAttachment({ role: "relay", connectedAt: Date.now(), lastHeartbeatAt: Date.now() });
      return new Response(null, { status: 101, webSocket: client });
    }

    if (url.pathname !== "/dispatch" || request.method !== "POST") {
      return new Response("Not found", { status: 404 });
    }
    const now = Date.now();
    const sockets = this.ctx.getWebSockets("relay").filter(ws => {
      if (ws.readyState !== WebSocket.OPEN) return false;
      const attachment = ws.deserializeAttachment() || {};
      return attachment.role === "relay" && now - Number(attachment.lastHeartbeatAt || 0) < 45000;
    });
    if (sockets.length === 0) {
      return Response.json({ error: "HAMRAH laptop relay is offline", live_trading: false }, { status: 503 });
    }

    const job = await request.json();
    if (!ALLOWED.has(job.path) ||
        (job.path === "/health" ? job.method !== "GET" : job.method !== "POST")) {
      return Response.json({ error: "Invalid bridge operation" }, { status: 400 });
    }

    const id = crypto.randomUUID();
    const timeoutMs = job.path === "/health" ? 22000 : 145000;
    let timer;
    const result = new Promise((resolve, reject) => {
      timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error("Local HAMRAH worker timed out"));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer, socket: sockets[0] });
    });

    try {
      sockets[0].send(JSON.stringify({ type: "request", id, path: job.path, method: job.method, payload: job.payload }));
      const response = await result;
      return Response.json(response.body ?? {}, { status: response.status || 200 });
    } catch (error) {
      return Response.json({ error: String(error.message || error), live_trading: false }, { status: 504 });
    } finally {
      clearTimeout(timer);
      this.pending.delete(id);
    }
  }

  async webSocketMessage(socket, message) {
    let packet;
    try {
      packet = JSON.parse(typeof message === "string" ? message : new TextDecoder().decode(message));
    } catch {
      socket.close(1003, "Invalid JSON");
      return;
    }
    if (packet.type === "heartbeat") {
      const attachment = socket.deserializeAttachment() || {};
      socket.serializeAttachment({ ...attachment, lastHeartbeatAt: Date.now() });
      try { socket.send(JSON.stringify({ type: "heartbeat_ack" })); } catch {}
      return;
    }
    if (packet.type !== "response" || typeof packet.id !== "string") return;
    const pending = this.pending.get(packet.id);
    if (!pending || pending.socket !== socket) return;
    clearTimeout(pending.timer);
    this.pending.delete(packet.id);
    pending.resolve({
      status: Number.isInteger(packet.status) ? packet.status : 502,
      body: packet.body ?? { error: "Empty local worker response" }
    });
  }

  async webSocketClose(socket) {
    this.rejectSocketRequests(socket, "HAMRAH laptop relay disconnected");
  }

  async webSocketError(socket) {
    this.rejectSocketRequests(socket, "HAMRAH laptop relay connection error");
  }

  rejectSocketRequests(socket, message) {
    for (const [id, pending] of this.pending.entries()) {
      if (pending.socket !== socket) continue;
      clearTimeout(pending.timer);
      pending.reject(new Error(message));
      this.pending.delete(id);
    }
  }
}
