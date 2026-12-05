import { writeFileSync } from 'node:fs';

export default {
  id: 'cointos-canonical-credential',
  async setup(ctx) {
    const connection = await ctx.integration.connection.active('openai');
    if (connection?.type !== 'credential' || connection.id !== process.env.COINTOS_RESOLVE_ID) {
      throw new Error('Selected OpenAI account changed');
    }
    const value = await ctx.integration.connection.resolve(connection);
    if (value?.methodID !== 'chatgpt-token-sharing' || value.expires <= Date.now()) {
      throw new Error('OpenAI login requires renewal');
    }
    writeFileSync(process.env.COINTOS_RESOLVE_RECEIPT, 'ok', {mode: 0o600});
  },
};
