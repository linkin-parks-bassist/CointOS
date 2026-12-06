// Direct-provider workers do not traverse the scheduler's inference gateway.
// Add their prepared startup instructions at the native system-context boundary.
import { request } from 'node:http';
import { closeSync, openSync, readFileSync } from 'node:fs';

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
    await ctx.session.hook('context', async event => {
      // Registrations are applied after plugin activation completes. Only a
      // session hook can acknowledge that the replacement refresh is live.
      if (process.env.COINTOS_OPENAI_LEASE_DIR) await leaseRequest('/ready');
      const path = process.env.COINTOS_NATIVE_CONTEXT;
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
