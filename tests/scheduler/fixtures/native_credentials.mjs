import { writeFileSync } from 'node:fs';

export default {
  id: 'fixture-native-credentials',
  async setup(ctx) {
    const integrationID = 'cointos-credential-fixture';
    const methodID = 'chatgpt-token-sharing';
    let refreshes = 0;
    await ctx.integration.transform(editor => editor.method.update({
      integrationID, method: { id: methodID, type: 'oauth', label: 'Synthetic OAuth' },
      async authorize() { return { mode: 'code', url: 'https://invalid.example/never-fetched',
        instructions: 'Synthetic OAuth only', async callback() { return {
          type: 'oauth', methodID, access: 'fake-old-access', refresh: 'fake-old-refresh', expires: 1,
          metadata: { clientID: 'fake-client' },
        }; } }; },
      async refresh(cached) {
        refreshes++;
        writeFileSync(ctx.options.counter, JSON.stringify(refreshes));
        if (ctx.options.role !== 'source') throw new Error('worker refreshed independently');
        return { ...cached, access: 'fake-current-access', refresh: 'fake-current-refresh', expires: 1e15 };
      },
    }));
    if (ctx.options.role === 'source') {
      const attempt = await ctx.integration.oauth.connect({ integrationID, methodID });
      await ctx.integration.oauth.complete({ integrationID, attemptID: attempt.data.attemptID, code: 'fake-code' });
    }
    const plugin = (await import(ctx.options.plugin)).default;
    await plugin.setup({ ...ctx, options: { role: ctx.options.role, integrationID, url: ctx.options.url } });
    if (ctx.options.role === 'worker') {
      await ctx.rpc.register({ id: 'fixture', events: {}, methods: { resolve: {
        input: { type: 'object' }, output: { type: 'object', additionalProperties: true },
      } } }, { async resolve() {
        return await ctx.integration.connection.resolve(await ctx.integration.connection.active(integrationID));
      } });
    }
    writeFileSync(ctx.options.ready, 'ready');
  },
};
