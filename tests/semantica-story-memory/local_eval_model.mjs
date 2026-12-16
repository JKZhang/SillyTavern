// Optional CPU replay adapter for the documented Qwen2.5 GGUF fixture.
// Install node-llama-cpp outside SillyTavern; point STORY_LLAMA_MODULE at its absolute dist/index.js.
import http from 'node:http';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const modulePath = process.env.STORY_LLAMA_MODULE;
const modelPath = process.env.STORY_MODEL_GGUF;
const port = Number(process.env.STORY_MODEL_PORT ?? 18773);
if (!modulePath || !modelPath || !path.isAbsolute(modulePath) || !path.isAbsolute(modelPath)
    || !Number.isInteger(port) || port < 1024 || port > 65535) {
    throw Error('Set both STORY_LLAMA_MODULE and STORY_MODEL_GGUF to absolute paths, and use a valid local port.');
}
const { getLlama, LlamaCompletion, LlamaText, SpecialTokensText } = await import(pathToFileURL(modulePath).href);
const llama = await getLlama({ gpu: false, build: 'never', logLevel: 'error' });
const model = await llama.loadModel({ modelPath, gpuLayers: 0 });
const context = await model.createContext({ contextSize: 2048, threads: 4 });
const sequence = context.getSequence();
const completion = new LlamaCompletion({ contextSequence: sequence });

function json(res, status, value) {
    res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(value));
}

let busy = false;
const server = http.createServer(async (req, res) => {
    if (req.url === '/health' && req.method === 'GET') return json(res, 200, { status: 'ready' });
    if (req.url !== '/v1/chat/completions' || req.method !== 'POST') return json(res, 404, { error: 'Not found' });
    if (busy) return json(res, 429, { error: 'The benchmark must run serially.' });
    busy = true;
    try {
        const chunks = [];
        let bytes = 0;
        for await (const chunk of req) {
            bytes += chunk.length;
            if (bytes > 65536) throw Error('Payload exceeds fixture limit');
            chunks.push(chunk);
        }
        const { messages, model: label, max_tokens: maxTokens } = JSON.parse(Buffer.concat(chunks).toString());
        if (!Array.isArray(messages) || !messages.length || messages.length > 64
            || !Number.isInteger(maxTokens) || maxTokens < 1 || maxTokens > 64) {
            throw Error('Malformed fixture messages');
        }
        const fragments = [];
        for (const message of messages) {
            if (!['system', 'user', 'assistant'].includes(message.role) || typeof message.content !== 'string') {
                throw Error('Unsupported fixture message');
            }
            // Qwen ChatML formatting; only framing markers are interpreted as special tokens.
            fragments.push(new SpecialTokensText('<|im_start|>'), message.role + '\n',
                message.content, new SpecialTokensText('<|im_end|>'), '\n');
        }
        fragments.push(new SpecialTokensText('<|im_start|>'), 'assistant\n');
        const prompt = LlamaText(...fragments).tokenize(model.tokenizer);
        if (prompt.length + maxTokens > 2048) throw Error('Fixture exceeds the configured context');
        await sequence.clearHistory();
        let generated = 0;
        const content = await completion.generateCompletion(prompt, {
            maxTokens, temperature: 0, seed: 7, trimWhitespaceSuffix: true,
            customStopTriggers: [LlamaText(new SpecialTokensText('<|im_end|>'))],
            onToken: tokens => { generated += tokens.length; },
        });
        return json(res, 200, {
            model: label, choices: [{ message: { role: 'assistant', content } }],
            usage: { prompt_tokens: prompt.length, completion_tokens: generated },
        });
    } catch (error) {
        return json(res, 400, { error: String(error) });
    } finally {
        busy = false;
    }
});
server.listen(port, '127.0.0.1', () => console.log('Local eval model listening on 127.0.0.1:' + port));
