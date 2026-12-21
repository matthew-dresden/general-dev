// Unit tests for the model profiles plugin (opencode 2 plugin API) and the registry it applies.
//
// opencode 2 loads a plugin module only when its default export has a string id and a setup
// function, and registers model changes through ctx.model.transform (a synchronous, replayable
// edit of the model collection). The fakes below follow the documented shapes of that API:
// build/plugins/server.mdx and build/plugins/migrate-v1.mdx in anomalyco/opencode at v2.6.6.
import { mkdtempSync, readFileSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"

const loadPlugin = async () => (await import("../plugins/model-profiles.js?v=" + Date.now())).default

let fail = 0
const check = (name, ok) => { if (!ok) fail++; console.log(`${ok ? "PASS" : "FAIL"}  ${name}`) }

// A fake plugin context holding only the domain the plugin uses. transform() records the
// callback the way the real registry does, so the test can replay it as often as it likes.
function fakeContext() {
  const transforms = []
  return {
    ctx: {
      options: {},
      model: {
        transform: async (callback) => {
          transforms.push(callback)
          return { dispose: async () => {} }
        },
      },
    },
    transforms,
  }
}

// A fake model editor over a plain list of model records, with the documented ModelEditor
// surface the plugin may call: list(providerID?) and update(providerID, modelID, fn).
function fakeEditor(models) {
  return {
    list: (providerID) => models.filter((m) => providerID === undefined || m.providerID === providerID),
    update: (providerID, modelID, update) => {
      const model = models.find((m) => m.providerID === providerID && m.id === modelID)
      if (!model) throw new Error(`no model ${providerID}/${modelID}`)
      update(model)
    },
  }
}

const fakeModels = () => [
  { providerID: "zai-max", id: "glm-5.3" },
  { providerID: "zai-max", id: "glm-5.3-flash" },
  { providerID: "zai-max", id: "glm-5.2" },
  { providerID: "openrouter", id: "glm-5.3" },
  { providerID: "openrouter", id: "glm-5.3-flash" },
  { providerID: "openrouter", id: "claude-opus-5" },
]

const find = (models, providerID, id) => models.find((m) => m.providerID === providerID && m.id === id)

const plugin = await loadPlugin()
check("default export has a stable string id", typeof plugin.id === "string" && plugin.id.length > 0)
check("default export has a setup function", typeof plugin.setup === "function")
check("default export has no V1 hook", plugin.config === undefined && plugin["chat.params"] === undefined)

const { ctx, transforms } = fakeContext()
await plugin.setup(ctx)
check("setup registers exactly one model transform", transforms.length === 1)

const models = fakeModels()
transforms[0](fakeEditor(models))

const zm = (id) => find(models, "zai-max", id)
const or = (id) => find(models, "openrouter", id)

check("zai-max glm-5.3 got the flagship profile as a body overlay",
  zm("glm-5.3").body.reasoning_effort === "max" && zm("glm-5.3").body.temperature === 1.0 && zm("glm-5.3").body.thinking.type === "enabled")
check("openrouter glm-5.3 identical to zai-max (single source)",
  JSON.stringify(or("glm-5.3").body) === JSON.stringify(zm("glm-5.3").body))
check("glm-5.3-flash got effort high on both providers",
  zm("glm-5.3-flash").body.reasoning_effort === "high" && or("glm-5.3-flash").body.reasoning_effort === "high")
check("unknown glm-5.2 untouched", zm("glm-5.2").body === undefined)
check("claude-opus-5 is a no-op: no body object created", or("claude-opus-5").body === undefined)
check("the profile is not written into settings or options", zm("glm-5.3").settings === undefined && zm("glm-5.3").options === undefined)

// profile precedence over an existing body: the registry wins, unknown keys survive
const owned = fakeModels()
find(owned, "openrouter", "glm-5.3").body = { reasoning_effort: "low", custom: "keep" }
transforms[0](fakeEditor(owned))
const ob = find(owned, "openrouter", "glm-5.3").body
check("registry wins over an existing body, unknown keys preserved", ob.reasoning_effort === "max" && ob.custom === "keep")

// the transform is replayed on every registry rebuild: replaying must not change the result
const replayed = fakeModels()
transforms[0](fakeEditor(replayed))
const once = JSON.stringify(replayed)
transforms[0](fakeEditor(replayed))
check("replaying the transform is idempotent", JSON.stringify(replayed) === once)

// disabled via env: nothing is registered
process.env.MODEL_PROFILES_DISABLED = "1"
const off = fakeContext()
await (await loadPlugin()).setup(off.ctx)
check("disabled plugin registers no transform", off.transforms.length === 0)
delete process.env.MODEL_PROFILES_DISABLED

// log: each applied profile is logged once even though the transform is replayed
const dir = mkdtempSync(join(tmpdir(), "model-profiles-"))
const logPath = join(dir, "applied.log")
process.env.MODEL_PROFILES_LOG = logPath
const logged = fakeContext()
await (await loadPlugin()).setup(logged.ctx)
const loggedModels = fakeModels()
logged.transforms[0](fakeEditor(loggedModels))
logged.transforms[0](fakeEditor(loggedModels))
const lines = readFileSync(logPath, "utf-8").trim().split("\n")
check("each applied profile is logged once", lines.length === 4 && new Set(lines.map((l) => l.slice(l.indexOf(" ") + 1))).size === 4)
check("the log names provider, model and the keys applied",
  lines.some((l) => l.endsWith(" applied zai-max/glm-5.3: temperature,thinking,reasoning_effort")) &&
  lines.some((l) => l.endsWith(" applied openrouter/glm-5.3-flash: temperature,thinking,reasoning_effort")))
delete process.env.MODEL_PROFILES_LOG
rmSync(dir, { recursive: true, force: true })

// --- lib/model-profiles.js + lib/request-body.js ---
const { applyProfileToBody, resolveProfile } = await import("../lib/model-profiles.js?v=" + Date.now())
const { withProfileBody } = await import("../lib/request-body.js?v=" + Date.now())

check("resolveProfile exact match", resolveProfile("glm-5.3")?.reasoning_effort === "max")
check("resolveProfile unknown", resolveProfile("moonshot.kimi-k2-thinking") === undefined)

const b1 = { model: "glm-5.3", reasoning_effort: "low", temperature: 0.2 }
applyProfileToBody(b1)
check("applyProfileToBody rewrites effort low -> max", b1.reasoning_effort === "max" && b1.temperature === 1.0 && b1.thinking.type === "enabled")
const b2 = { model: "kimi-k2-thinking", temperature: 0.2 }
applyProfileToBody(b2)
check("applyProfileToBody unknown model untouched", b2.temperature === 0.2 && b2.reasoning_effort === undefined)

const r1 = await withProfileBody("https://x/v1", { method: "POST", body: JSON.stringify({ model: "glm-5.3", reasoning_effort: "low" }) })
check("withProfileBody string body rewritten", JSON.parse(r1.init.body).reasoning_effort === "max")
const r2 = await withProfileBody("https://x/v1", { method: "GET" })
check("withProfileBody no body passes through", r2.init.method === "GET" && r2.init.body === undefined)
const r3 = await withProfileBody("https://x/v1", { method: "POST", body: "not json" })
check("withProfileBody non-JSON passes through", r3.init.body === "not json")
const req4 = new Request("https://x/v1/chat", { method: "POST", body: JSON.stringify({ model: "glm-5.3-flash", reasoning_effort: "low" }) })
const r4 = await withProfileBody(req4, undefined)
const r4body = await r4.input.clone().text()
check("withProfileBody Request body rewritten", JSON.parse(r4body).reasoning_effort === "high")

console.log(fail === 0 ? "\nALL TESTS PASSED" : `\n${fail} FAILED`)
process.exit(fail ? 1 : 0)
