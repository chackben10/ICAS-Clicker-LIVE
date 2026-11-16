import { readFile } from 'node:fs/promises';
import { HubDeck, keyImage } from './engine.mjs';

const args = new Map();
for (let index = 2; index < process.argv.length - 1; index += 2) args.set(process.argv[index], process.argv[index + 1]);
const contexts = new Map();
let settings = { baseUrl: 'http://127.0.0.1:1337', token: '' };
try {
    settings = { ...settings, ...JSON.parse(await readFile(new URL('./connection.json', import.meta.url), 'utf8')) };
} catch {
    // Source checkouts use the default local Hub port.
}

function localBase() {
    const url = new URL(settings.baseUrl);
    if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) || url.username || url.password) {
        throw new Error('Set the local Hub address in Connection Settings');
    }
    return url.origin;
}

async function request(route, payload) {
    const url = new URL(route, `${localBase()}/`);
    if (url.origin !== localBase()) throw new Error('A local Hub route is required');
    const headers = { 'Content-Type': 'application/json' };
    if (settings.token) headers['X-Production-Hub-Token'] = settings.token;
    let response;
    try {
        response = await fetch(url, {
            method: payload === undefined ? 'GET' : 'POST', headers,
            body: payload === undefined ? undefined : JSON.stringify(payload),
            signal: AbortSignal.timeout(payload === undefined ? 3000 : 15000),
        });
    } catch {
        throw new Error(payload === undefined ? 'Hub unavailable' : 'Result unknown. Check outputs.');
    }
    const body = await response.text();
    let data;
    try { data = JSON.parse(body); } catch { data = body; }
    if (!response.ok || data?.ok === false) {
        if (response.status === 401) throw new Error('Enter the Hub token in Connection Settings');
        if (response.status === 409) throw new Error('Settings changed. Refresh and try again.');
        const results = data?.action_results || data?.actionResults || [];
        const failed = results.find(value => value.ok === false);
        const message = failed ? `Failed ${failed.action_type}. Check outputs.` : `Action failed (${response.status}). Check outputs.`;
        throw new Error(message);
    }
    return data;
}

const websocket = new WebSocket(`ws://127.0.0.1:${Number(args.get('-port'))}`);
function send(event, context, payload) {
    if (websocket.readyState === WebSocket.OPEN) websocket.send(JSON.stringify({ event, context, payload }));
}
function render() {
    const cells = deck.cells();
    for (const [context, action] of contexts) {
        const feedback = deck.feedback(action.slot);
        if (String(feedback.value).length > 24) {
            const text = `${feedback.value}     `;
            const offset = Math.floor(Date.now() / 1500) * 5 % text.length;
            feedback.value = (text + text).slice(offset, offset + 24);
        }
        feedback.hint = deck.busy ? 'Working' : deck.page === 'tracks' ? `Playing ${deck.nowPlaying || '—'}` : 'Turn · push · tap';
        const payload = action.controller === 'Encoder'
            ? { event: 'setFeedback', payload: feedback }
            : { event: 'setImage', payload: { image: keyImage(cells[action.slot]), target: 0 } };
        const serialized = JSON.stringify(payload);
        if (action.lastRender !== serialized) {
            send(payload.event, context, payload.payload);
            action.lastRender = serialized;
        }
    }
}
const deck = new HubDeck(request, render);
let heartbeat;
websocket.addEventListener('open', () => {
    websocket.send(JSON.stringify({ event: args.get('-registerEvent'), uuid: args.get('-pluginUUID') }));
    send('getGlobalSettings', args.get('-pluginUUID'));
    heartbeat = setInterval(() => void deck.refresh(), 2000);
});
websocket.addEventListener('message', async message => {
    let event;
    try { event = JSON.parse(message.data); } catch { return; }
    const { context, payload = {} } = event;
    try {
        if (event.event === 'didReceiveGlobalSettings') {
            settings = { ...settings, ...payload.settings };
            await deck.refresh();
            if (deck.connected) await deck.perform(() => deck.loadLists());
        } else if (event.event === 'willAppear' || event.event === 'didReceiveSettings') {
            const controller = payload.controller || 'Keypad';
            const slot = Number(payload.settings?.slot ?? (payload.coordinates?.column + (controller === 'Keypad' ? 9 * payload.coordinates?.row : 0)));
            if (!Number.isInteger(slot) || slot < 0 || slot >= (controller === 'Encoder' ? 6 : 36)) return;
            contexts.set(context, { controller, slot, device: event.device });
            if (controller === 'Encoder') send('setFeedbackLayout', context, { layout: 'strip.json' });
            else send('setTitle', context, { title: '', target: 0 });
            render();
        } else if (event.event === 'willDisappear') {
            contexts.delete(context);
        } else if (event.event === 'deviceDidDisconnect') {
            for (const [id, action] of contexts) if (action.device === event.device) contexts.delete(id);
            deck.home();
        } else {
            const action = contexts.get(context);
            if (!action) return;
            if (event.event === 'keyDown') await deck.press(action.slot);
            if (event.event === 'dialRotate') await deck.rotate(action.slot, payload.ticks);
            if (event.event === 'dialDown') await deck.push(action.slot);
            if (event.event === 'touchTap') await deck.touch(action.slot);
        }
    } catch {
        deck.lastResult = 'Action failed. Check outputs.';
        render();
    }
});
websocket.addEventListener('close', () => {
    clearInterval(heartbeat);
    process.exit(0);
});
websocket.addEventListener('error', () => {
    clearInterval(heartbeat);
    process.exit(1);
});
