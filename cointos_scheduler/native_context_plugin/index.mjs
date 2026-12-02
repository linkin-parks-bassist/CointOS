// Direct-provider workers do not traverse the scheduler's inference gateway.
// Add their prepared startup instructions at the native system-context boundary.
import { readFileSync } from 'node:fs';

export default {
  id: 'cointos-native-context',
  async setup(ctx) {
    await ctx.session.hook('context', event => {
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
