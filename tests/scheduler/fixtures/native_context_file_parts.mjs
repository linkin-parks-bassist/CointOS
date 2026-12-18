// Disposable plugin contract fixture. All paths and file bytes are fake.
import { strict as assert } from 'node:assert';
import { pathToFileURL } from 'node:url';

delete process.env.COINTOS_OPENAI_LEASE_DIR;
delete process.env.COINTOS_NATIVE_CONTEXT;
delete process.env.COINTOS_STATION_ORIENTATION;
const plugin = (await import(pathToFileURL(process.argv[2]).href)).default;
const hooks = {};
const ctx = {
  session: { hook: async (name, handler) => { hooks[`session.${name}`] = handler; } },
  tool: { hook: async (name, handler) => { hooks[`tool.${name}`] = handler; } },
};
await plugin.setup(ctx);
const after = hooks['tool.execute.after'];
assert.equal(typeof after, 'function');

const base64Pdf = Buffer.from('%PDF-1.4 generated fixture').toString('base64');
const pdfEvent = {
  tool: 'read', status: 'completed', input: { path: '/generated/sample.pdf' },
  result: {
    output: 'PDF read successfully',
    content: [
      { type: 'text', text: 'PDF read successfully' },
      { type: 'file', uri: `data:application/pdf;base64,${base64Pdf}`,
        mime: 'application/pdf', name: '/generated/sample.pdf' },
    ],
    metadata: { truncated: false },
  },
};
await after(pdfEvent);
assert.equal(pdfEvent.result.content.length, 2);
assert.deepEqual(pdfEvent.result.content[0], { type: 'text', text: 'PDF read successfully' });
const notice = pdfEvent.result.content[1];
assert.equal(notice.type, 'text');
assert.match(notice.text, /\/generated\/sample\.pdf/);
assert.match(notice.text, /pdftotext/);
assert.ok(!notice.text.includes(base64Pdf));
assert.ok(!('uri' in notice));
assert.equal(pdfEvent.result.output, 'PDF read successfully');
assert.deepEqual(pdfEvent.result.metadata, { truncated: false });

const imagePart = { type: 'file', uri: 'data:image/png;base64,AAAA',
  mime: 'image/png', name: '/generated/image.png' };
const imageEvent = { tool: 'read', status: 'completed',
  input: { path: '/generated/image.png' }, result: { content: [imagePart] } };
await after(imageEvent);
assert.deepEqual(imageEvent.result.content, [imagePart]);

const textEvent = { tool: 'read', status: 'completed', input: { path: '/generated/note.txt' },
  result: { content: [{ type: 'text', text: 'plain text' }] } };
const beforeText = structuredClone(textEvent);
await after(textEvent);
assert.deepEqual(textEvent, beforeText);

const failedEvent = { tool: 'read', status: 'error', input: { path: '/generated/sample.pdf' },
  error: new Error('generated failure') };
await after(failedEvent);
assert.ok(failedEvent.error instanceof Error);
assert.ok(!('result' in failedEvent));

const missingResult = { tool: 'read', status: 'completed', input: { path: '/generated/sample.pdf' } };
await after(missingResult);
assert.ok(!('result' in missingResult));

console.log('native context file-part regression passed');
