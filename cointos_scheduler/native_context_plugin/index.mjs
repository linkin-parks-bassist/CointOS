// Direct-provider workers do not traverse the scheduler's inference gateway.
// Add their prepared startup instructions at the native system-context boundary.
import { request } from 'node:http';
import { closeSync, openSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';

// Run KT inside the worker's filesystem boundary, using its actual actor grant.
function renderedOrientation(kt, env, address) {
  let rendered;
  try {
    const output = execFileSync(kt, ['open', '--json', address], {
      cwd: env.KT_MCP_PROJECT_DIR, env: {...process.env, ...env},
      encoding: 'utf8', timeout: 30000, stdio: ['ignore','pipe','ignore'],
    });
    rendered = JSON.parse(output).rendered;
  } catch {
    throw new Error('Unable to load bound orientation: ' + address);
  }
  if (typeof rendered !== 'string') throw new Error('Invalid orientation: ' + address);
  return rendered;
}

function startupOrientations() {
  if (!process.env.COINTOS_STATION_ORIENTATION) return [];
  const {kt, env, root, owner} = JSON.parse(process.env.COINTOS_STATION_ORIENTATION);
  const registry = JSON.parse(readFileSync(env.KT_CONFIG, 'utf8'));
  const sections = [];
  if (owner) {
    // Only this subprocess uses the owner's registry so relative inlines mean
    // what they mean in the owner's orientation. No child MCP binding changes.
    const scope = join(owner, 'knowledge-tools');
    const ownerEnv = {...env, KT_MCP_PROJECT_DIR:owner, KT_CONFIG:join(scope,'roots.json'),
      KT_ACCESS_STATE_DIR:join(scope,'access')};
    sections.push(['Owning identity orientation (reference; your own persona still governs this job)',
      renderedOrientation(kt, ownerEnv, 'local:where/am/i.md')]);
  }
  if (registry.roots?.station?.path === root &&
      statSync(join(root, 'where/am/i.md'), {throwIfNoEntry:false})?.isFile()) {
    sections.push(['Station orientation (station:where/am/i.md)',
      renderedOrientation(kt, env, 'station:where/am/i.md')]);
  }
  return sections;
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

function omittedFileNotice(part, input) {
  const rawName = part.name || part.filename || input?.path || 'attached file';
  const name = String(rawName).replace(/\s+/g, ' ').trim().slice(0, 300) || 'attached file';
  const mime = typeof part.mime === 'string' && part.mime.trim() ? part.mime.trim() : 'unknown type';
  return `[File attachment omitted from tool output: ${name} (${mime}). ` +
    `Only text and image content parts are sent to providers, so these file bytes are not kept ` +
    `in conversation history. Extract text with a command such as pdftotext before reading it.]`;
}

function withoutFileAttachments(result, input) {
  if (!result || !Array.isArray(result.content)) return result;
  let changed = false;
  const content = result.content.map(part => {
    if (!part || typeof part !== 'object' || part.type !== 'file') return part;
    const mime = typeof part.mime === 'string' ? part.mime.toLowerCase() : '';
    if (mime.startsWith('image/')) return part;
    changed = true;
    return { type: 'text', text: omittedFileNotice(part, input) };
  });
  return changed ? { ...result, content } : result;
}

export default {
  id: 'cointos-native-context',
  async setup(ctx) {
    if (typeof ctx.tool?.hook === 'function') {
      await ctx.tool.hook('execute.after', event => {
        if (!event || event.status !== 'completed') return;
        const result = withoutFileAttachments(event.result, event.input);
        if (result !== event.result) event.result = result;
      });
    }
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
      // Registrations are applied after plugin activation completes. Refresh
      // the worker row from canonical access before each provider request, and
      // acknowledge that the replacement refresh is live.
      if (process.env.COINTOS_OPENAI_LEASE_DIR) await leaseRequest('/ready');
      const path = process.env.COINTOS_NATIVE_CONTEXT;
      orientation ??= startupOrientations();
      for (const [label, text] of orientation) {
        if (text && !event.system.some(p => p.text?.includes(text))) {
          event.system.push({type: 'text', text: label + ':\n' + text});
        }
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
      if (Array.isArray(packet.history) && packet.history.length > 0) {
        const lines = packet.history
          .filter(m => m && typeof m.content === 'string' && m.content.trim())
          .map(m => m.content.trim());
        if (lines.length > 0) {
          const histBlock = 'Recent event history (retained across refresh; handled=true events were already answered):\n\n' + lines.join('\n\n');
          if (!event.system.some(p => p.text === histBlock)) {
            event.system.push({ type: 'text', text: histBlock });
          }
        }
      }
    });
  },
};
