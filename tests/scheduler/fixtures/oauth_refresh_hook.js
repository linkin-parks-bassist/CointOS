// Disposable native runtime contract fixture. All credentials and URLs are fake.
import { Plugin } from "@opencode/plugin/effect"
import { Effect } from "effect"
import { writeFileSync } from "node:fs"

export default Plugin.define({
  id: "cointos.oauth-hook-fixture",
  effect: (ctx) => Effect.gen(function* () {
    const calls = { originalAuthorize: 0, originalRefresh: 0, partialRefresh: 0, fullAuthorize: 0, fullRefresh: 0 }
    const integrationID = "cointos-oauth-fixture"
    const method = { id: "fixture", type: "oauth", label: "Fake OAuth fixture" }
    const fake = { type: "oauth", methodID: "fixture", access: "fake-access",
      refresh: "fake-refresh", expires: 1, metadata: { clientID: "fake-client" } }
    const authorize = (name) => () => Effect.sync(() => {
      calls[name]++
      return { mode: "code", url: "https://invalid.example/never-fetched",
        instructions: "Synthetic fixture, no browser.", callback: () => Effect.succeed(fake) }
    })
    const refresh = (name) => (credential) => Effect.sync(() => {
      calls[name]++
      return { ...credential, expires: Date.now() + 3600000 }
    })
    const connectAndResolve = () => Effect.gen(function* () {
      const attempt = yield* ctx.integration.oauth.connect({ integrationID, methodID: method.id })
      yield* ctx.integration.oauth.complete({ integrationID, attemptID: attempt.data.attemptID, code: "fake-code" })
      const connection = yield* ctx.integration.connection.active(integrationID)
      const value = yield* ctx.integration.connection.resolve(connection)
      if (value.expires <= Date.now()) throw new Error("Fixture credential did not refresh")
    })
    yield* ctx.integration.transform((editor) => editor.method.update({
      integrationID, method, authorize: authorize("originalAuthorize"), refresh: refresh("originalRefresh"),
    }))
    // An untyped partial update is intentionally a contract probe, not production usage.
    yield* ctx.integration.transform((editor) => editor.method.update({
      integrationID, method, refresh: refresh("partialRefresh"),
    }))
    yield* connectAndResolve()
    yield* ctx.integration.transform((editor) => editor.method.update({
      integrationID, method, authorize: authorize("fullAuthorize"), refresh: refresh("fullRefresh"),
    }))
    yield* connectAndResolve()
    writeFileSync(ctx.options.output, JSON.stringify({ version: ctx.app.version, calls }))
  }),
})
