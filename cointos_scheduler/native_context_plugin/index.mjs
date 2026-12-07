// Direct-provider workers do not traverse the scheduler's inference gateway.
// Add their prepared startup instructions at the native system-context boundary.
import { request } from 'node:http';
import { closeSync, openSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';

// Run KT inside the worker's filesystem boundary, using its actual actor grant.
function stationOrientation() {
  if (!process.env.COINTOS_STATION_ORIENTATION) return '';
  const {kt, env, root} = JSON.parse(process.env.COINTOS_STATION_ORIENTATION);
  const registry = JSON.parse(readFileSync(env.KT_CONFIG, 'utf8'));
  if (registry.roots?.station?.path !== root ||
      !statSync(join(root, 'where/am/i.md'), {throwIfNoEntry:false})?.isFile()) return '';
  let rendered;
  try {
    const output = execFileSync(kt, ['open', '--json', 'station:where/am/i.md'], {
      cwd: env.KT_MCP_PROJECT_DIR, env: {...process.env, ...env},
      encoding: 'utf8', timeout: 30000, stdio: ['ignore','pipe','ignore'],
    });
    rendered = JSON.parse(output).rendered;
  } catch {
    throw new Error('Unable to load the bound station orientation');
  }
  if (typeof rendered !== 'string') throw new Error('Invalid station orientation');
  return rendered;
}

async function leaseRequest(path = '/') {
  const fd = openSync(process.env.COINTOS_OPENAI_LEASE_DIR, 'r');
  try {
    const response = await new Promise((resolve, reject) => {
      const call = request({socketPath: `/proc/self/fd/${fd}/openai-access.sock`, path, method: 'POST'}, resolve);
      call.on('error', reject);
      call.setTimeout(50_000, () => call.destroy(new Error('OpenAI access lookup timed out')));
      call.end();
    });
    // Retained workers may still have the previous parent listener loaded.
    if (path === '/ready' && [204, 404].includes(response.statusCode)) {
      response.resume();
      return;
    }
    if (response.statusCode !== 200) {
      response.resume();
      throw new Error('Canonical OpenAI login could not issue an access token');
    }
    const chunks = [];
    for await (const chunk of response) chunks.push(chunk);
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } finally {
    closeSync(fd);
  }
}

export default {
  id: 'cointos-native-context',
  async setup(ctx) {
    if (process.env.COINTOS_OPENAI_LEASE_DIR) {
      await ctx.integration.transform(editor => {
        const method = editor.method.list('openai').find(m => m.id === 'chatgpt-token-sharing');
        if (!method) throw new Error('OpenCode token-sharing method unavailable');
        editor.method.update({
          integrationID: 'openai', method,
          authorize: async () => { throw new Error('Manage this login in the canonical OpenCode client'); },
          refresh: () => leaseRequest(),
        });
      });
    }
    let orientation;
    await ctx.session.hook('context', async event => {
      // Registrations are applied after plugin activation completes. Only a
      // session hook can acknowledge that the replacement refresh is live.
      if (process.env.COINTOS_OPENAI_LEASE_DIR) await leaseRequest('/ready');
      const path = process.env.COINTOS_NATIVE_CONTEXT;
      orientation ??= stationOrientation();
      if (orientation && !event.system.some(p => p.text?.includes(orientation))) {
        event.system.push({type: 'text', text: 'Station orientation (station:where/am/i.md):\n' + orientation});
      }
      if (!path && process.env.COINTOS_STATION_ORIENTATION) return;
      if (!path) throw new Error('CointOS native context path is missing');
      const packet = JSON.parse(readFileSync(path, 'utf8'));
      if (packet.version !== 1 || typeof packet.instructions !== 'string') {
        throw new Error('CointOS native startup context is invalid');
      }
      if (packet.instructions && !event.system.some(p => p.text === packet.instructions)) {
        event.system.push({ type: 'text', text: packet.instructions });
      }
    });
  },
};
