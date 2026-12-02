// Run the real plugin function with a synthetic child and virtual time.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const { EventEmitter } = require('node:events')

async function fixture() {
  let now = 0
  const timers = []
  const child = new EventEmitter()
  child.stdin = new EventEmitter()
  child.stdout = new EventEmitter()
  child.kills = 0
  child.stdin.end = (value) => { child.input = JSON.parse(value) }
  child.kill = () => { child.kills++; child.emit('close', 1) }
  const context = vm.createContext({
    Buffer,
    setTimeout(fn, delay) { const timer = { fn, due: now + delay }; timers.push(timer); return timer },
    clearTimeout(timer) { timer.cancelled = true },
  })
  const source = fs.readFileSync(process.argv[2], 'utf8')
  const module = new vm.SourceTextModule(source, { context })
  await module.link((name) => {
    const values = name === '@opencode/plugin/effect' ? { Plugin: { define: (x) => x } } :
      name === 'effect' ? { Effect: {} } : name === 'node:child_process' ? {
        spawn(executable, args) {
          assert.equal(executable, 'python3')
          assert(!args.join(' ').includes('FAKE-REFRESH-SECRET'))
          return child
        },
      } : null
    assert(values, name)
    return new vm.SyntheticModule(Object.keys(values), function () {
      for (const [key, value] of Object.entries(values)) this.setExport(key, value)
    }, { context })
  })
  await module.evaluate()
  return {
    child,
    run(credential) {
      return module.namespace.refreshThroughAuthority({ database: '/fake/db', repository: '/fake/repo' }, credential)
    },
    tick(ms) {
      now += ms
      for (const timer of timers)
        if (!timer.cancelled && timer.due <= now) { timer.cancelled = true; timer.fn() }
    },
  }
}

async function main() {
  const credential = { type: 'oauth', methodID: 'chatgpt-token-sharing',
    metadata: { clientID: 'fake-client' }, refresh: 'FAKE-REFRESH-SECRET',
    access: 'fake-access', expires: 1e15 }
  // A valid broker may wait 25 seconds for its lock, then spend 20 seconds
  // redeeming. The plugin must not kill it inside that accepted window.
  const valid = await fixture()
  const result = valid.run(credential)
  valid.tick(45000)
  assert.equal(valid.child.kills, 0)
  valid.child.stdout.emit('data', Buffer.from(JSON.stringify(credential)))
  valid.child.emit('close', 0)
  assert.equal((await result).access, credential.access)
  valid.tick(100000)
  assert.equal(valid.child.kills, 0)
  // A genuinely hung child still has a bounded lifetime and a secret-free error.
  const hung = await fixture()
  const failure = hung.run(credential)
  hung.tick(100000)
  await assert.rejects(failure, /^Error: OAuth authority unavailable; no native refresh fallback$/)
  assert.equal(hung.child.kills, 1)
  console.log('OAuth plugin timeout regression passed')
}
main().catch((error) => { console.error(error); process.exitCode = 1 })
