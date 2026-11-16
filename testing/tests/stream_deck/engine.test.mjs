import test from 'node:test';
import assert from 'node:assert/strict';
import { HubDeck, keyImage } from '../../../Production_Hub_App/stream_deck/org.icas.productionhub.sdPlugin/engine.mjs';

function fixture() {
    const calls = [];
    const config = {
        revision: 0, slots: Array.from({ length: 36 }, () => ({ command: 'blank', label: '' })),
        dials: ['service_logo', 'testimony_logo', 'macro', 'focus', 'playlist', 'status'],
        selections: { service_logo: 'logo-1', testimony_logo: 'logo-2', macro: 'Worship', playlist: 'Pads' },
    };
    const state = { config, autoShow: false, clicker: true, focus: { enabled: true, debounceSeconds: 10 }, tracking: { enabled: false, requested: false } };
    const responses = {
        '/api/stream-deck/state': state,
        '/service_logos': { items: [{ uuid: 'logo-1', name: 'Sunday' }, { uuid: 'logo-2', name: 'Testimony' }] },
        '/macros': { items: [{ name: 'Worship' }] }, '/audio/playlists': { items: ['Pads'] },
        '/audio/tracks?playlist=Pads': { items: ['C (Major).wav', 'D minor.wav'] },
        '/audio/active': 'item: C (Major).wav', '/auto-show': { enabled: false },
        '/clicker-presentation-activation': { enabled: true },
        '/presentation-focus-time': { enabled: true, debounceSeconds: 10 },
        '/api/camera/subject-tracking': state.tracking,
    };
    const request = async (route, payload) => {
        calls.push([route, payload]);
        if (route === '/api/stream-deck/config') {
            assert.equal(payload.revision, state.config.revision);
            state.config = { ...state.config, revision: state.config.revision + 1, selections: { ...state.config.selections, ...payload.selections } };
            return structuredClone(state.config);
        }
        if (payload !== undefined) return { ok: true };
        if (!(route in responses)) throw new Error('Missing fixture ' + route);
        return structuredClone(responses[route]);
    };
    const deck = new HubDeck(request);
    return { deck, calls, config, state, responses, request };
}

const presetCases = [
    ['stream_beginning', { preset: 'stream_beginning' }], ['camera', { preset: 'camera' }],
    ['show_slides', { preset: 'show_slides' }], ['service_logo', { preset: 'service_logo', service_logo_uuid: 'logo-1' }],
    ['testimonies', { preset: 'testimonies', service_logo_uuid: 'logo-2' }],
    ['ending_stream', { preset: 'ending_stream' }], ['clear_slide', { preset: 'clear_slide' }],
    ['nsc_setup', { preset: 'nsc_setup' }],
    ['camera_clear', { preset: 'camera', clearslide: true }],
    ['logo_clear', { preset: 'service_logo', service_logo_uuid: 'logo-1', clearslide: true }],
];
for (const [command, expected] of presetCases) {
    test('one press sends the browser contract for ' + command, async () => {
        const { deck, calls, config } = fixture();
        config.slots[0] = { command, label: command };
        await deck.refresh();
        await deck.press(0);
        const writes = calls.filter(([, payload]) => payload !== undefined);
        assert.deepEqual(writes, [[`/preset${command.endsWith('_clear') ? '?clearslide=true' : ''}`, expected]]);
    });
}

test('macro and pad commands retain complete identifiers', async () => {
    const { deck, calls, config } = fixture();
    config.slots[0] = { command: 'macro', label: 'Macro' };
    config.slots[1] = { command: 'pads', label: 'Pads' };
    await deck.refresh();
    await deck.press(0);
    assert.ok(calls.some(([route, data]) => route === '/macro' && data.name === 'Worship' && data.macro_name === 'Worship'));
    await deck.press(1);
    await deck.press(0);
    assert.equal(deck.page, 'tracks');
    await deck.press(0);
    assert.ok(calls.some(([route, data]) => route === '/audio/trigger' && data.track === 'C (Major).wav' && data.playlist === 'Pads'));
    assert.equal(deck.nowPlaying, 'C (Major).wav');
    await deck.press(35);
    assert.ok(calls.some(([route]) => route === '/audio/clear'));
    await deck.press(27);
    assert.equal(deck.page, 'pads');
});

test('logo menus save separate selections and never trigger output', async () => {
    const { deck, calls, config, state } = fixture();
    config.slots[0] = { command: 'testimony_picker', label: 'Pick' };
    await deck.refresh();
    await deck.press(0);
    await deck.press(0);
    assert.equal(deck.page, 'home');
    assert.equal(state.config.selections.testimony_logo, 'logo-1');
    assert.equal(state.config.selections.service_logo, 'logo-1');
    assert.deepEqual(calls.filter(([route, payload]) => payload !== undefined).map(([route]) => route), ['/api/stream-deck/config']);
});

test('long menus page and Back/Home keep the expected actions', async () => {
    const { deck, config, responses } = fixture();
    responses['/macros'].items = Array.from({ length: 60 }, (_, i) => ({ name: `Macro ${i}` }));
    config.slots[0] = { command: 'macro_picker', label: 'Pick' };
    await deck.refresh();
    await deck.press(0);
    assert.equal(deck.cells()[26].label, 'Macro 26');
    await deck.press(30);
    assert.equal(deck.cells()[0].label, 'Macro 27');
    await deck.press(29);
    assert.equal(deck.cells()[0].label, 'Macro 0');
    await deck.press(28);
    assert.equal(deck.page, 'home');
});

test('removed choices block cue execution', async () => {
    const { deck, config, calls, responses } = fixture();
    config.slots[0] = { command: 'service_logo', label: 'Logo' };
    responses['/service_logos'].items = [];
    await deck.refresh();
    await deck.press(0);
    assert.match(deck.lastResult, /Choose logo/);
    assert.equal(calls.filter(([route]) => route === '/preset').length, 0);
});

for (const [command, route, enabled] of [
    ['auto_show', '/auto-show', true], ['clicker', '/clicker-presentation-activation', false],
    ['focus', '/presentation-focus-time', false], ['tracking', '/api/camera/subject-tracking', true],
]) {
    test('fresh desired state used for ' + command, async () => {
        const { deck, config, calls } = fixture();
        config.slots[0] = { command, label: command };
        await deck.refresh();
        await deck.press(0);
        assert.ok(calls.some(([path, body]) => path === route && body?.enabled === enabled));
    });
}

test('tracking can cancel a pending start and displays observed status', async () => {
    const { deck, config, state, calls } = fixture();
    config.slots[0] = { command: 'tracking', label: 'PTZ Auto-track' };
    state.tracking.requested = true;
    await deck.refresh();
    assert.equal(deck.cells()[0].subtitle, 'Starting');
    await deck.press(0);
    assert.ok(calls.some(([route, body]) => route === '/api/camera/subject-tracking' && body?.enabled === false));
    state.tracking.enabled = true;
    await deck.refresh();
    assert.equal(deck.cells()[0].subtitle, 'ON');
});

test('dials browse without running cues, push saves, and touch opens picker', async () => {
    const { deck, calls, state } = fixture();
    await deck.refresh();
    await deck.loadLists();
    await deck.rotate(0, 1);
    assert.equal(calls.filter(([, body]) => body !== undefined).length, 0);
    assert.equal(deck.feedback(0).value, 'Testimony');
    await deck.push(0);
    assert.equal(state.config.selections.service_logo, 'logo-2');
    await deck.touch(2);
    assert.equal(deck.page, 'macro_picker');
    await deck.rotate(3, -100);
    assert.match(deck.feedback(3).value, /^0 sec/);
    await deck.push(3);
    assert.ok(calls.some(([route, body]) => route === '/presentation-focus-time' && body?.debounceSeconds === 0));
});

test('duplicate presses are dropped, timed-out actions are never replayed', async () => {
    const { deck, config, calls, request } = fixture();
    config.slots[0] = { command: 'camera', label: 'Camera' };
    let release;
    deck.request = async (route, payload) => {
        if (route === '/preset') {
            calls.push([route, payload]);
            await new Promise(resolve => { release = resolve; });
            throw new Error('Result unknown. Check outputs.');
        }
        return request(route, payload);
    };
    await deck.refresh();
    const first = deck.press(0);
    await deck.press(0);
    assert.equal(calls.filter(([route]) => route === '/preset').length, 1);
    release();
    await first;
    await deck.refresh();
    assert.equal(calls.filter(([route]) => route === '/preset').length, 1);
    assert.match(deck.lastResult, /unknown/);
});

test('layout changes wait for Home, reconnect never emits actions', async () => {
    const { deck, config, state, calls } = fixture();
    config.slots[0] = { command: 'macro_picker', label: 'Pick' };
    await deck.refresh();
    await deck.press(0);
    state.config = structuredClone(config);
    state.config.slots[0] = { command: 'clear_slide', label: 'Clear' };
    await deck.refresh();
    assert.equal(deck.config.slots[0].command, 'macro_picker');
    deck.home();
    assert.equal(deck.cells()[0].command, 'clear_slide');
    const writesBefore = calls.filter(([, body]) => body !== undefined).length;
    deck.connected = false;
    await deck.press(0);
    await deck.refresh();
    assert.equal(calls.filter(([, body]) => body !== undefined).length, writesBefore);
});

test('custom endpoints go through existing routes and input matching', async () => {
    const { deck, config, calls, responses } = fixture();
    responses['/admin/endpoints'] = { items: [{ key: 'my_camera', name: 'Custom Camera', enabled: true,
        route: '/preset', allowed_methods: ['POST'], inputs: [], match_rules: [{ operator: 'equals', input_name: 'preset', value: 'camera' }] }] };
    config.slots[0] = { command: 'endpoint:my_camera', label: 'Custom', inputs: { clearslide: true } };
    await deck.refresh();
    await deck.press(0);
    assert.ok(calls.some(([route, body]) => route === '/preset' && body?.preset === 'camera' && body.clearslide));
});

test('key images escape operator labels and expose state in words', () => {
    const image = keyImage({ label: 'Camera <script>', subtitle: 'OFF', icon: 'tracking', color: 'bad', command: 'tracking' });
    const svg = Buffer.from(image.split(',')[1], 'base64').toString();
    assert.ok(svg.includes('&lt;script&gt;'));
    assert.ok(svg.includes('OFF'));
    assert.ok(!svg.includes('<script>'));
});
