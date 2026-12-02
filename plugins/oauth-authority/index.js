import { Plugin } from "@opencode/plugin/effect"
import { Effect } from "effect"
import { spawn } from "node:child_process"

const methodID = "chatgpt-token-sharing"

export function refreshThroughAuthority(options, credential) {
  return new Promise((resolve, reject) => {
    // Options are administrator-controlled paths, never shell command strings.
    const child = spawn(options.python ?? "python3", [
      "-m", "cointos_scheduler.oauth_authority",
      "--database", options.database, "refresh",
    ], { cwd: options.repository, stdio: ["pipe", "pipe", "ignore"] })
    const chunks = []
    let size = 0
    const fail = () => reject(new Error("OAuth authority unavailable; no native refresh fallback"))
    // Allow the authority's 25s lock wait plus 20s exchange and startup overhead.
    // Killing inside that valid window can make a redeemed token ambiguous.
    const timer = setTimeout(() => { child.kill("SIGKILL"); fail() }, 50000)
    child.on("error", fail)
    child.stdin.on("error", fail)
    child.stdout.on("data", (chunk) => {
      size += chunk.length
      if (size > 1048576) { child.kill("SIGKILL"); fail(); return }
      chunks.push(chunk)
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      if (code !== 0) { fail(); return }
      try {
        const value = JSON.parse(Buffer.concat(chunks).toString("utf8"))
        if (value.type !== "oauth" || value.methodID !== methodID ||
            value.metadata?.clientID !== credential.metadata?.clientID ||
            typeof value.access !== "string" || typeof value.refresh !== "string" ||
            !Number.isFinite(value.expires)) { fail(); return }
        resolve(value)
      } catch { fail() }
    })
    child.stdin.end(JSON.stringify(credential))
  })
}

export default Plugin.define({
  id: "cointos.oauth-authority",
  effect: (ctx) => Effect.gen(function* () {
    const options = ctx.options
    if (typeof options.database !== "string" || !options.database.startsWith("/") ||
        typeof options.repository !== "string" || !options.repository.startsWith("/")) {
      return yield* Effect.die(new Error("OAuth authority requires absolute database and repository paths"))
    }
    yield* ctx.integration.transform((editor) => {
      const method = editor.method.list("openai").find((m) => m.type === "oauth" && m.id === methodID)
      if (!method) throw new Error("Unsupported OpenCode: token-sharing method missing")
      if (typeof editor.method.refresh !== "function") {
        throw new Error("OAuth authority requires the native refresh-only hook patch; not active")
      }
      editor.method.refresh({
        integrationID: "openai",
        methodID,
        refresh: (credential) => Effect.tryPromise({
          try: () => refreshThroughAuthority(options, credential),
          catch: () => new Error("OAuth authority refused refresh; re-enrollment may be required"),
        }),
      })
    })
  }),
})
