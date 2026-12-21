// Model profiles plugin (opencode 2 plugin API): applies the shared registry to every model that
// has a profile, as a request body overlay. The registry itself and its rationale live in
// lib/model-profiles.js (single source of truth).
//
// opencode 2 loads a plugin whose default export has a string id and a setup function (the
// loader in anomalyco/opencode at v2.6.6, packages/core/src/plugin/module.ts, checks exactly
// that, so no package import is needed), and a .js file under ~/.config/opencode/plugins/ is
// discovered without a config entry. The V1 hooks this file used are gone:
//   - config (edit model options at load)  -> ctx.model.transform, below
//   - chat.params (edit options per call)  -> not needed: the registry values are raw request
//     body fields (thinking, reasoning_effort), which a session "context" hook cannot carry
//     (its options are the protocol's semantic names), while a model's body overlay is applied
//     after the request is built and so has the last word over the reasoning options opencode
//     synthesizes itself (build/plugins/migrate-v1.mdx and build/plugins/server.mdx).
//
// A model transform is replayed whenever the registry is rebuilt, so the callback is
// synchronous and idempotent: it sets each profile key on the model's body, the registry winning
// over a body that already carries the key and unknown keys surviving.
//
// Env overrides:
//   MODEL_PROFILES_DISABLED=1   skip application entirely
//   MODEL_PROFILES_LOG=<path>   append each applied profile to this file, once per model
import { resolveProfile } from "../lib/model-profiles.js"

export default {
  id: "model-profiles",

  async setup(ctx) {
    if (process.env.MODEL_PROFILES_DISABLED === "1") return

    const logPath = process.env.MODEL_PROFILES_LOG
    let appendFileSync
    if (logPath) {
      ;({ appendFileSync } = await import("node:fs"))
    }
    const logged = new Set()
    const logOnce = (key, keys) => {
      if (!logPath || logged.has(key)) return
      logged.add(key)
      appendFileSync(logPath, `${new Date().toISOString()} applied ${key}: ${keys.join(",")}\n`)
    }

    await ctx.model.transform((editor) => {
      for (const model of editor.list()) {
        const profile = resolveProfile(model.id)
        if (!profile || Object.keys(profile).length === 0) continue
        editor.update(model.providerID, model.id, (draft) => {
          draft.body = { ...(draft.body ?? {}), ...structuredClone(profile) }
        })
        logOnce(`${model.providerID}/${model.id}`, Object.keys(profile))
      }
    })
  },
}
