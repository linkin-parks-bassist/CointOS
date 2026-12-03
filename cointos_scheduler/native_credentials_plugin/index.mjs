// Supported stock OpenCode plugin APIs; native login stays on the source server.
const methodID = 'chatgpt-token-sharing';
const object = { type: 'object', additionalProperties: true };

export default {
  id: 'cointos-native-credentials',
  async setup(ctx) {
    const integrationID = ctx.options.integrationID ?? 'openai';
    if (ctx.options.role === 'source') {
      await ctx.rpc.register({
        id: 'cointos.credentials', events: {},
        methods: { resolve: { input: { type: 'object', additionalProperties: false,
          properties: { id: { type: 'string' }, clientID: { type: 'string' } }, required: ['id', 'clientID'] },
          output: object } },
      }, {
        async resolve(input) {
          const { data: integration } = await ctx.integration.get({ integrationID });
          const connection = integration?.connections.find(item => item.type === 'credential' && item.id === input.id);
          if (!connection) throw new Error('credential account is unavailable');
          const value = await ctx.integration.connection.resolve(connection);
          if (value?.type !== 'oauth' || value.methodID !== methodID || value.metadata?.clientID !== input.clientID)
            throw new Error('credential account has changed');
          return value;
        },
      });
      return;
    }
    if (ctx.options.role !== 'worker') throw new Error('credential plugin requires source or worker role');
    await ctx.integration.transform(editor => {
      const method = editor.method.list(integrationID).find(item => item.type === 'oauth' && item.id === methodID);
      if (!method) throw new Error('native ChatGPT credential method is unavailable');
      editor.method.update({ integrationID, method,
        async authorize() { throw new Error('Connect ChatGPT through the ordinary source OpenCode session'); },
        async refresh(cached) {
          const response = await fetch(ctx.options.url, { method: 'POST',
            headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + process.env.COINTOS_SCHEDULER_INSTANCE_TOKEN },
            body: JSON.stringify({ clientID: cached.metadata?.clientID }), signal: AbortSignal.timeout(45000) });
          if (!response.ok) throw new Error('canonical credential source unavailable: ' + response.status);
          const value = await response.json();
          if (value.type !== 'oauth' || value.methodID !== methodID || value.metadata?.clientID !== cached.metadata?.clientID)
            throw new Error('canonical credential account mismatch');
          return value;
        },
      });
    });
  },
};
