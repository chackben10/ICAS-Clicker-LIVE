import { randomUUID } from 'node:crypto';

const NAVIGATION = new Set(['home','back','previous','next','service_picker','testimony_picker','macro_picker','pads','settings','status','refresh','refresh_audio','refresh_menu','test']);
const DIAL_PAGES = {service_logo:'service_picker',testimony_logo:'testimony_picker',macro:'macro_picker',playlist:'pads',status:'status'};

export async function handleDeckInput(deck, request, action, type, payload = {}, id = randomUUID()) {
    if (!['keyDown','dialDown','dialRotate','touchTap'].includes(type)) return;
    const cell = action.controller === 'Keypad' ? deck.cells()[action.slot] : null;
    const command = cell?.command || deck.dialCommand(action.slot) || 'blank';
    const label = cell?.label || (command === 'blank' ? 'Unused' : command.replaceAll('_',' '));
    // Older Hub releases have no input-receipt API. Monitoring is an explicit
    // development capability, so absent flags must use the normal cue routes.
    if (deck.state?.inputMonitoring !== true) {
        deck.testMode = false;
        if (type === 'keyDown') await deck.press(action.slot);
        if (type === 'dialRotate') await deck.rotate(action.slot,payload.ticks);
        if (type === 'dialDown') await deck.push(action.slot);
        if (type === 'touchTap') await deck.touch(action.slot);
        return {status:deck.lastError ? 'Failed' : 'Handled',detail:deck.lastResult};
    }
    const wasBusy = deck.busy;
    const ack = await request('/api/stream-deck/input', {
        id, type, controller:action.controller, slot:action.slot, page:deck.page,
        label:String(label).slice(0,160), command:String(command).slice(0,160),
        ticks:type === 'dialRotate' ? Math.trunc(payload.ticks || 0) : 0,
    });
    if (!ack.received) throw new Error('Hub did not acknowledge input');
    if (ack.duplicate) return;
    deck.testMode = !!ack.testMode;
    let status = ack.testMode ? 'Test only' : 'Handled';
    let detail = 'Received by Hub';
    try {
        deck.lastError = false;
        if (wasBusy && type !== 'dialRotate') {
            status = 'Ignored'; detail = 'Received while another action was working';
        } else if (ack.testMode) {
            if (type === 'keyDown') {
                if (command === 'open_playlist') await deck.perform(()=>deck.open('tracks',cell.value));
                else if (command === 'select') { deck.home(); deck.changed(); }
                else if (NAVIGATION.has(command)) await deck.press(action.slot);
            } else if (type === 'dialRotate') await deck.rotate(action.slot,payload.ticks);
            else if (DIAL_PAGES[command]) await deck.perform(()=>deck.open(DIAL_PAGES[command]));
            detail = 'Input test: no live cue sent';
        } else {
            if (type === 'keyDown') await deck.press(action.slot);
            if (type === 'dialRotate') await deck.rotate(action.slot,payload.ticks);
            if (type === 'dialDown') await deck.push(action.slot);
            if (type === 'touchTap') await deck.touch(action.slot);
            detail = ['blank','info'].includes(command) ? 'Unused or display-only control' : deck.lastResult;
        }
        if (deck.lastError) { status = 'Failed'; detail = deck.lastResult; }
    } catch (error) {
        status = 'Failed'; detail = error.message || 'Input handling failed';
        deck.lastResult = detail; deck.changed();
    }
    try { await request('/api/stream-deck/input-result',{id,status,detail:String(detail).slice(0,240)}); }
    catch { /* The Hub receipt remains visible even if the result report is interrupted. */ }
    deck.changed();
    return {status,detail};
}
