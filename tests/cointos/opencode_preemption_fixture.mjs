import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const SESSION_ID = "ses_test";
const EPHEMERAL_ID = "opencode_ses_test";

export async function startInbox(plugin, session = {}) {
  const previousEnv = {
    COINTOS_ROOT: process.env.COINTOS_ROOT,
    COINTOS_URL: process.env.COINTOS_URL,
    COINTOS_OPENCODE_TUI: process.env.COINTOS_OPENCODE_TUI,
    COINTOS_OPENCODE_SESSION: process.env.COINTOS_OPENCODE_SESSION,
  };
  const originalFetch = globalThis.fetch;

  const tmp = mkdtempSync(join(tmpdir(), "cointos-inbox-fixture-"));
  const root = join(tmp, "cointos");
  mkdirSync(root, { recursive: true });
  writeFileSync(join(root, "token"), "tok-test\n");

  let controller;
  const stream = new ReadableStream({ start(value) { controller = value; } });
  let ready;
  const connected = new Promise(resolve => { ready = resolve; });
  globalThis.fetch = async (url, opts) => {
    if (url.endsWith("/external_sessions")) {
      return Response.json({ id: EPHEMERAL_ID, token: "sess-tok" });
    }
    if (url.includes("/inbox?follow=1")) {
      opts.signal.addEventListener("abort", () => controller.close(), { once: true });
      ready();
      return new Response(stream, { headers: { "Content-Type": "text/event-stream" } });
    }
    throw new Error("Unexpected fixture request");
  };
  process.env.COINTOS_ROOT = root;
  process.env.COINTOS_URL = "http://127.0.0.1:4222";
  process.env.COINTOS_OPENCODE_TUI = String(process.ppid);
  process.env.COINTOS_OPENCODE_SESSION = SESSION_ID;

  const ctx = { location: { directory: tmp }, session: { ...session, hook: async () => {} } };
  const close = () => {
    const watched = globalThis.__cointosInboxWatched;
    watched?.get(SESSION_ID)?.abort.abort();
    watched?.delete(SESSION_ID);
    globalThis.fetch = originalFetch;
    for (const [key, value] of Object.entries(previousEnv)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    rmSync(tmp, { recursive: true, force: true });
  };

  try {
    await plugin.setup(ctx);
    await connected;
  } catch (err) {
    await close();
    throw err;
  }

  const send = (events) => {
    const chunk = events
      .map((ev) => `id: ${ev.seq}\ndata: ${JSON.stringify(ev)}\n\n`)
      .join("");
    controller.enqueue(new TextEncoder().encode(chunk));
  };

  return { send, close };
}
