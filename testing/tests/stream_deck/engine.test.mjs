import {handleDeckInput} from '../../../Production_Hub_App/stream_deck/org.icas.productionhub.sdPlugin/input.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import { HubDeck, keyImage, dialText, stripSurface } from '../../../Production_Hub_App/stream_deck/org.icas.productionhub.sdPlugin/engine.mjs';

function fixture() {
    const calls = [];
    const config = {
        revision: 0, slots: Array.from({ length: 36 }, () => ({ command: 'blank', label: '' })),
        dials: ['service_logo', 'testimony_logo', 'macro', 'focus', 'playlist', 'status'],
        selections: { service_logo: 'logo-1', testimony_logo: 'logo-2', macro: 'Worship', playlist: 'Pads' },
    };
    const state = { config, inputMonitoring: true, autoShow: false, clicker: true, pauseStream: false, focus: { enabled: true, debounceSeconds: 10 } };
    const responses = {
        '/api/stream-deck/state': state,
        '/service_logos': { items: [{ uuid: 'logo-1', name: 'Sunday' }, { uuid: 'logo-2', name: 'Testimony' }] },
        '/macros': { items: [{ name: 'Worship' }] }, '/audio/playlists': { items: ['Pads'] },
        '/audio/tracks?playlist=Pads': { items: ['C (Major).wav', 'D minor.wav'] },
        '/audio/active': 'item: C (Major).wav', '/auto-show': { enabled: false },
        '/clicker-presentation-activation': { enabled: true },
        '/presentation-focus-time': { enabled: true, debounceSeconds: 10 },
        '/pause-stream': { enabled: false },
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
    await deck.press(31);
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
    ['focus', '/presentation-focus-time', false], ['pause_stream', '/pause-stream', true],
]) {
    test('fresh desired state used for ' + command, async () => {
        const { deck, config, calls } = fixture();
        config.slots[0] = { command, label: command };
        await deck.refresh();
        await deck.press(0);
        assert.ok(calls.some(([path, body]) => path === route && body?.enabled === enabled));
    });
}

test('pause button uses fresh Hub state and clearly displays the active hold', async () => {
    const {deck, config, state, calls, responses} = fixture();
    config.slots[17] = {command:'pause_stream', label:'Pause Stream', icon:'pause'};
    await deck.refresh();
    assert.equal(deck.cells()[17].subtitle, 'OFF');
    // Another controller paused after our last refresh: press must now resume.
    responses['/pause-stream'].enabled = true;
    state.pauseStream = true;
    await deck.refresh();
    assert.equal(deck.cells()[17].subtitle, 'ON');
    const svg = Buffer.from(keyImage(deck.cells()[17]).split(',')[1], 'base64').toString();
    assert.match(svg, /data-icon="pause"/);
    assert.match(svg, /#ff95a6/);
    assert.match(svg, />ON</);
    await deck.press(17);
    assert.deepEqual(calls.filter(([path, body]) => path === '/pause-stream' && body !== undefined), [['/pause-stream', {enabled:false}]]);
    assert.equal(calls.filter(([path]) => path === '/preset').length, 0);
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
    const image = keyImage({ label: 'Camera <script>', subtitle: 'OFF', icon: 'toggle', color: 'bad', command: 'auto_show' });
    const svg = Buffer.from(image.split(',')[1], 'base64').toString();
    assert.ok(svg.includes('&lt;script&gt;'));
    assert.ok(svg.includes('OFF'));
    assert.ok(!svg.includes('<script>'));
});


test('dial headers identify their controls online and offline', async () => {
    const { deck } = fixture();
    const titles = ['Service Logo', 'Testimony Logo', 'Macro', 'Focus Time', 'Pad Playlist', 'Status'];
    assert.deepEqual(titles.map((_, i) => deck.feedback(i).title), [...titles.slice(0, 4), '', '']);
    await deck.refresh();
    assert.deepEqual(titles.map((_, i) => deck.feedback(i).title), titles);
});


test('home cues use the choice displayed on their dial without a separate push', async () => {
    const { deck, calls, config } = fixture();
    config.slots[0] = { command: 'service_logo', label: 'Service Logo' };
    config.slots[1] = { command: 'testimonies', label: 'Testimonies' };
    config.slots[2] = { command: 'macro', label: 'Run Macro' };
    await deck.refresh();
    await deck.loadLists();
    await deck.rotate(0, 1);
    assert.equal(deck.feedback(0).value, 'Testimony');
    assert.equal(deck.cells()[0].subtitle, 'Testimony');
    await deck.press(0);
    assert.deepEqual(calls.filter(([route]) => route === '/preset').at(-1)[1], {preset: 'service_logo', service_logo_uuid: 'logo-2'});
    await deck.rotate(1, 1);
    await deck.press(1);
    assert.deepEqual(calls.filter(([route]) => route === '/preset').at(-1)[1], {preset: 'testimonies', service_logo_uuid: 'logo-1'});
    await deck.rotate(2, 1);
    await deck.press(2);
    assert.deepEqual(calls.filter(([route]) => route === '/macro').at(-1)[1], {macro_name:'Worship', name:'Worship'});
});

test('touch pickers replace pending dial previews and return home', async () => {
    const { deck } = fixture();
    await deck.refresh();
    await deck.loadLists();
    await deck.rotate(0, 1);
    await deck.touch(0);
    assert.equal(deck.page, 'service_picker');
    await deck.press(0);
    assert.equal(deck.page, 'home');
    assert.equal(deck.feedback(0).value, 'Sunday');
    await deck.touch(1);
    assert.equal(deck.page, 'testimony_picker');
    await deck.touch(2);
    assert.equal(deck.page, 'macro_picker');
});

test('unused dials stay blank and never issue requests', async () => {
    const { deck, calls, config } = fixture();
    config.dials[4] = config.dials[5] = 'blank';
    await deck.refresh();
    calls.length = 0;
    for (const index of [4, 5]) {
        assert.deepEqual(deck.feedback(index), {title:'', value:'', hint:''});
        await deck.rotate(index, 1);
        await deck.push(index);
        await deck.touch(index);
    }
    assert.deepEqual(calls, []);
});

test('empty logo selectors default independently to Basic Service Logo', async () => {
    const { deck, config, responses } = fixture();
    config.selections.service_logo = config.selections.testimony_logo = '';
    responses['/service_logos'].items.push({uuid:'basic', name:'Basic Service Logo'});
    await deck.refresh();
    await deck.loadLists();
    assert.equal(deck.selections().service_logo, 'basic');
    assert.equal(deck.selections().testimony_logo, 'basic');
    assert.equal(deck.feedback(0).value, 'Basic Service Logo');
    assert.equal(deck.feedback(1).value, 'Basic Service Logo');
});

test('Clear Music sends only the audio clear command', async () => {
    const { deck, config, calls } = fixture();
    config.slots[31] = {command:'clear_pads', label:'Clear Music'};
    await deck.refresh();
    await deck.press(31);
    assert.deepEqual(calls.filter(([, payload]) => payload !== undefined), [['/audio/clear', {}]]);
});


test('connecting after Hub starts loads logo names without replaying cues', async () => {
    const { deck, calls, request } = fixture();
    deck.request = async () => { throw Error('Hub offline'); };
    await deck.refresh();
    assert.equal(deck.connected, false);
    deck.request = request;
    calls.length = 0;
    await deck.refresh();
    assert.equal(deck.feedback(0).value, 'Sunday');
    assert.equal(deck.feedback(1).value, 'Testimony');
    assert.deepEqual(calls.filter(([, payload]) => payload !== undefined), []);
});


test('empty macro choice defaults to Presentation Macro without replacing saved choices', async () => {
    const { deck, config, responses } = fixture();
    config.selections.macro = '';
    responses['/macros'].items.push({name:'Presentation Macro'});
    await deck.refresh();
    assert.equal(deck.selections().macro, 'Presentation Macro');
    await deck.saveSelection('macro', 'Worship');
    await deck.loadLists();
    assert.equal(deck.selections().macro, 'Worship');
});

test('dial names stay on two static lines with distinct presentation variants', () => {
    const names = ['Presentation Macro', 'Presentation Streamer Macro', 'Presentation Picture-in-Picture Macro', 'Presentation Fullscreen Macro'];
    const shown = names.map(value => dialText({title:'Macro', value}));
    assert.deepEqual(shown, [
        {value:'Presentation Macro', valueDetail:''},
        {value:'Presentation', valueDetail:'Streamer'},
        {value:'Presentation', valueDetail:'Picture-in-Picture'},
        {value:'Presentation', valueDetail:'Fullscreen'},
    ]);
    assert.equal(new Set(shown.map(value => JSON.stringify(value))).size, names.length);
    assert.deepEqual(dialText({title:'Service Logo',value:'Basic Service Logo'}), {value:'Basic Service Logo', valueDetail:''});
    assert.deepEqual(dialText({title:'',value:''}), {value:'', valueDetail:''});
});


test('paired cues use clear bands only on combined actions and retain selected names', () => {
    const svg = cell => Buffer.from(keyImage(cell).split(',')[1], 'base64').toString();
    for (const command of ['camera','show_slides','clear_slide','service_logo','macro','nsc_setup','status']) {
        assert.doesNotMatch(svg({command,label:command,icon:'cue',subtitle:''}), /data-role="clear-band"/);
    }
    const camera = svg({command:'camera_clear',label:'Camera',subtitle:'',icon:'camera'});
    assert.match(camera, /data-icon="camera"/);
    assert.match(camera, /data-role="clear-band"/);
    assert.match(camera, />Camera<\/text>/);
    assert.equal((camera.match(/>\+ Clear Slide<\/text>/g)||[]).length, 1);
    const logo = svg({command:'logo_clear',label:'Service Logo',subtitle:'Basic Service Logo',icon:'logo'});
    assert.match(logo, /data-icon="logo"/);
    assert.match(logo, />Basic Service Logo<\/text>/);
    const macro = svg({command:'macro',label:'Run Macro',subtitle:'Presentation Picture-in-Picture Macro',icon:'macro'});
    assert.match(macro, />Presentation<\/text>/);
    assert.match(macro, />Picture-in-Picture<\/text>/);
    assert.match(svg({command:'stream_beginning',label:'Stream Beginning',subtitle:''}), /data-icon="broadcast"/);
    assert.match(svg({command:'nsc_setup',label:'NSC Setup',subtitle:''}), /#ffc354/);
    assert.match(svg({command:'status',label:'Status',subtitle:''}), /#b7c1cf/);
    assert.match(svg({command:'clear_slide',label:'Clear Slide',subtitle:''}), /#602a39/);
    assert.match(svg({command:'auto_show',label:'Auto-Show',subtitle:'OFF'}), /cx="32"/);
    assert.match(svg({command:'auto_show',label:'Auto-Show',subtitle:'ON'}), /cx="68"/);
    const blank = svg({command:'blank',label:'',subtitle:''});
    assert.doesNotMatch(blank, /data-icon|<text/);
});

test('color family strip highlights macro and leaves unused dials empty', () => {
    const svg = command => Buffer.from(stripSurface(command).split(',')[1], 'base64').toString();
    assert.match(svg('macro'), /#302b40/);
    assert.match(svg('macro'), /#bb9bed/);
    assert.doesNotMatch(svg('blank'), /<text|#bb9bed/);
});


test('pads use clear names, a fixed audio toolbar and plain-text playback status', async () => {
    const {deck,responses,config,calls} = fixture();
    config.slots[0] = {command:'pads',label:'Pads'};
    responses['/audio/active'] = 'C (Major)';
    await deck.refresh();
    await deck.press(0);
    assert.equal(deck.cells()[0].subtitle, 'Selected playlist');
    assert.equal(deck.cells()[31].command, 'clear_pads');
    await deck.press(0);
    assert.equal(deck.cells()[0].label, 'C (Major)');
    assert.equal(deck.cells()[0].track, 'C (Major).wav');
    assert.equal(deck.cells()[33].subtitle, 'C (Major)');
    assert.equal(deck.cells()[34].command, 'refresh_audio');
    assert.equal(deck.cells()[29].command, 'info');
    assert.equal(deck.cells()[30].command, 'info');
    assert.deepEqual(calls.filter(([route]) => route === '/audio/trigger'), []);
    const svg=Buffer.from(keyImage(deck.cells()[0]).split(',')[1],'base64').toString();
    assert.match(svg, />C<\/text>/);
    assert.match(svg, />Major<\/text>/);
});

test('unavailable pad tracks show a recoverable screen and never play audio', async () => {
    const {deck,request,calls} = fixture();
    await deck.refresh();
    deck.request = async (route,payload) => {
        if (route.startsWith('/audio/tracks')) throw Error('ProPresenter offline');
        return request(route,payload);
    };
    await deck.perform(()=>deck.open('tracks','Pads'));
    assert.equal(deck.page, 'tracks');
    assert.equal(deck.cells()[0].label, 'Tracks unavailable');
    assert.equal(deck.cells()[0].subtitle, 'Check ProPresenter');
    assert.equal(deck.cells()[34].command, 'refresh_audio');
    await deck.press(0);
    assert.deepEqual(calls.filter(([route])=>route==='/audio/trigger'), []);
});

test('each active selector has its own color and unused segments stay neutral', () => {
    const svg=command=>Buffer.from(stripSurface(command).split(',')[1],'base64').toString();
    for (const [command,color] of [['service_logo','#79c4ff'],['testimony_logo','#71d0ca'],['macro','#bb9bed'],['focus','#ffc354']]) assert.match(svg(command),new RegExp(color));
    assert.doesNotMatch(svg('blank'), /#79c4ff|#71d0ca|#bb9bed|#ffc354/);
});


test('logo and macro pickers share the new toolbar and show saved selections', async () => {
    const {deck,calls} = fixture();
    await deck.refresh();
    for (const [page,icon,color] of [['service_picker','logo','#223346'],['testimony_picker','logo','#203a3c'],['macro_picker','macro','#302b40']]) {
        await deck.open(page);
        const cells=deck.cells();
        assert.equal(cells[0].icon,icon);
        assert.equal(cells[0].color,color);
        assert.ok(cells.some(value=>value.chosen));
        assert.equal(cells[27].icon,'back');
        assert.equal(cells[28].icon,'home');
        assert.equal(cells[29].command,'info');
        assert.equal(cells[30].command,'info');
        assert.equal(cells[34].command,'refresh_menu');
        assert.match(cells[32].label,/Selected/);
        const chosen=cells.find(value=>value.chosen);
        const svg=Buffer.from(keyImage(chosen).split(',')[1],'base64').toString();
        assert.match(svg, /✓ Selected/);
    }
    assert.deepEqual(calls.filter(([,payload])=>payload!==undefined), []);
});

test('status tiles update with live state, retain unknowns and issue no cues', async () => {
    const {deck,calls,state} = fixture();
    state.integrations=[{name:'ProPresenter',status:'Offline'},{name:'OBS',status:'Connected'}];
    await deck.refresh();
    await deck.open('status');
    let cells=deck.cells();
    assert.equal(cells[0].subtitle,'Connected');
    assert.equal(cells[1].health,'bad');
    assert.equal(cells[2].health,'good');
    assert.equal(cells[3].subtitle,'Unknown');
    state.integrations[0].status='Connected';
    await deck.refresh();
    cells=deck.cells();
    assert.equal(cells[1].subtitle,'Connected');
    assert.equal(cells[1].health,'good');
    deck.connected = false;
    cells = deck.cells();
    assert.equal(cells[1].subtitle,'Unknown');
    assert.equal(cells[1].health,'neutral');
    assert.equal(cells[3].subtitle,'Unknown');
    assert.equal(cells[34].command,'refresh_menu');
    assert.deepEqual(calls.filter(([,payload])=>payload!==undefined), []);
});


test('input-test mode logs every control and blocks live cues, clears and focus writes', async () => {
    const {deck,config,request,calls,state} = fixture();
    state.testMode = true;
    config.dials[5] = 'blank';
    config.slots[0] = {command:'camera',label:'Camera'};
    config.slots[1] = {command:'clear_pads',label:'Clear Music'};
    config.slots[2] = {command:'service_picker',label:'Logos'};
    await deck.refresh();
    const telemetry=[];
    const monitored = async (route,payload) => {
        if (route === '/api/stream-deck/input') {telemetry.push(payload);return {received:true,testMode:true};}
        if (route === '/api/stream-deck/input-result') {telemetry.push(payload);return {ok:true};}
        return request(route,payload);
    };
    calls.length=0;
    for (const slot of [0,1,35]) await handleDeckInput(deck,monitored,{controller:'Keypad',slot},'keyDown',{},'key-'+slot);
    await handleDeckInput(deck,monitored,{controller:'Encoder',slot:3},'dialDown',{},'focus-push');
    await handleDeckInput(deck,monitored,{controller:'Encoder',slot:5},'touchTap',{},'blank-touch');
    await handleDeckInput(deck,monitored,{controller:'Encoder',slot:3},'dialRotate',{ticks:2},'focus-turn');
    assert.equal(telemetry.filter(value=>value.type).length,6);
    assert.deepEqual(calls.filter(([,payload])=>payload!==undefined),[]);
    await handleDeckInput(deck,monitored,{controller:'Keypad',slot:2},'keyDown',{},'open-logos');
    assert.equal(deck.page,'service_picker');
    assert.ok(telemetry.filter(value=>value.status).every(value=>value.status==='Test only'));
});

test('unacknowledged and duplicate input never runs an action', async () => {
    const {deck,config,calls} = fixture();
    config.slots[0] = {command:'camera',label:'Camera'};
    await deck.refresh();calls.length=0;
    await assert.rejects(handleDeckInput(deck,async()=>({received:false}),{controller:'Keypad',slot:0},'keyDown'),/acknowledge/);
    await handleDeckInput(deck,async()=>({received:true,duplicate:true}),{controller:'Keypad',slot:0},'keyDown');
    assert.deepEqual(calls,[]);
});

test('editable names, icons, accents and display styles reach the rendered output', () => {
    const svg=Buffer.from(keyImage({command:'camera_clear',label:'My Camera',icon:'slides',accent:'#123456',subtitle:''}).split(',')[1],'base64').toString();
    assert.match(svg,/>My Camera<\/text>/);
    assert.match(svg,/data-icon="slides"/);
    assert.match(svg,/#123456/);
    const strip=Buffer.from(stripSurface('macro',{macro:{accent:'#abcdef',background:'#102030'}}).split(',')[1],'base64').toString();
    assert.match(strip,/#abcdef/);assert.match(strip,/#102030/);
});


test('production input uses live actions without developer telemetry or stale test mode', async () => {
    const {deck,state,config,request,calls} = fixture();
    state.inputMonitoring=false;state.testMode=false;
    config.slots[0]={command:'camera',label:'Camera'};
    await deck.refresh();deck.testMode=true;calls.length=0;
    await handleDeckInput(deck,request,{controller:'Keypad',slot:0},'keyDown');
    assert.equal(deck.testMode,false);
    assert.deepEqual(calls.filter(([,payload])=>payload!==undefined),[['/preset',{preset:'camera'}]]);
    assert.ok(!calls.some(([path])=>path.includes('/input')));
});

test('older Hub without input monitoring supports keys, dial push, rotation and touch', async () => {
    const {deck,state,config,request,calls} = fixture();
    delete state.inputMonitoring;
    delete state.testMode;
    config.slots[0] = {command:'camera',label:'Camera'};
    await deck.refresh();
    deck.testMode = true;
    const legacyRequest = async (route, payload) => {
        if (route.startsWith('/api/stream-deck/input')) throw new Error('404: legacy Hub has no input receipt API');
        return request(route, payload);
    };
    calls.length = 0;
    await handleDeckInput(deck,legacyRequest,{controller:'Keypad',slot:0},'keyDown');
    assert.equal(deck.testMode,false);
    assert.deepEqual(calls.filter(([,payload])=>payload!==undefined),[['/preset',{preset:'camera'}]]);
    await handleDeckInput(deck,legacyRequest,{controller:'Encoder',slot:3},'dialRotate',{ticks:2});
    assert.equal(deck.preview.focus,11);
    await handleDeckInput(deck,legacyRequest,{controller:'Encoder',slot:3},'dialDown');
    assert.ok(calls.some(([route,payload])=>route==='/presentation-focus-time'&&payload?.debounceSeconds===11));
    await handleDeckInput(deck,legacyRequest,{controller:'Encoder',slot:0},'touchTap');
    assert.equal(deck.page,'service_picker');
    assert.ok(!calls.some(([route])=>route.startsWith('/api/stream-deck/input')));
});


test('the removed PTZ Auto-Track key is not offered anywhere', async () => {
    const { deck, calls } = fixture();
    await deck.refresh();
    await deck.open('settings');
    assert.ok(!deck.cells().some(cell => cell.command === 'tracking'));
    await deck.open('status');
    assert.ok(!deck.cells().some(cell => /PTZ/.test(cell.label || '')));
    assert.ok(!deck.statusLines().some(line => /PTZ/.test(line || '')));
    assert.equal(calls.filter(([route]) => route.startsWith('/api/camera')).length, 0);
});
