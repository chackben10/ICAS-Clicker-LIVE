const PAGE_SIZE = 27;
const MENU_NAMES = {
    service_picker: 'Service Logos', testimony_picker: 'Testimony Logos',
    macro_picker: 'Macros', pads: 'Pad Playlists', tracks: 'Pad Tracks',
    settings: 'Settings', status: 'Status',
};
const PICKERS = { service_picker: 'service_logo', testimony_picker: 'testimony_logo', macro_picker: 'macro' };
const DIAL_PICKERS = { service_logo: 'service_picker', testimony_logo: 'testimony_picker', macro: 'macro_picker', playlist: 'pads' };
const PRESETS = new Set(['stream_beginning', 'camera', 'show_slides', 'service_logo', 'testimonies', 'ending_stream', 'clear_slide', 'nsc_setup']);

function item(label, command, extra = {}) {
    return { label, command, color: '#234c73', icon: 'cue', ...extra };
}

function failureMessage(error) {
    const detail = error?.detail ?? error;
    if (typeof detail === 'string') return detail;
    return detail?.message || detail?.error || 'Check outputs';
}

export class HubDeck {
    constructor(request, changed = () => {}) {
        this.request = request;
        this.changed = changed;
        this.connected = false;
        this.testMode = false;
        this.state = null;
        this.config = null;
        this.page = 'home';
        this.pageIndex = 0;
        this.menuItems = [];
        this.menuError = '';
        this.playlist = '';
        this.nowPlaying = '';
        this.busy = false;
        this.refreshing = false;
        this.lastResult = 'Waiting for Hub';
        this.lists = { logos: [], macros: [], playlists: [] };
        this.preview = {};
        this.statusIndex = 0;
        this.lastError = false;
        this.lastPressed = -1;
    }

    async refresh() {
        if (this.refreshing) return;
        this.refreshing = true;
        const wasConnected = this.connected;
        try {
            const previousTracking = this.state?.tracking;
            this.state = await this.request('/api/stream-deck/state');
            this.connected = true;
            this.testMode = !!this.state.testMode;
            if (!this.config || (this.page === 'home' && !this.busy)) this.config = this.state.config;
            if (!wasConnected) await this.loadLists();
            if (previousTracking?.requested && !previousTracking.enabled && !this.state.tracking.requested && !this.state.tracking.enabled) {
                this.lastResult = this.state.tracking.message || 'PTZ tracking is OFF';
                this.statusIndex = 4;
            }
            if (['pads', 'tracks'].includes(this.page)) {
                try {
                    const active = await this.request('/audio/active');
                    const value = String(active || '').trim();
                    this.nowPlaying = value.match(/^item:\s*(.+)$/im)?.[1] || value || ((this.state?.integrations || []).some(value => value.name === 'ProPresenter' && value.status === 'Offline') ? 'Unavailable' : 'No audio reported');
                } catch {
                    this.nowPlaying = 'Unavailable';
                }
            }
        } catch (error) {
            this.connected = false;
            this.lastResult = failureMessage(error.message);
        } finally {
            this.refreshing = false;
            this.changed();
        }
    }

    selections() {
        return this.state?.config?.selections || {};
    }

    home() {
        this.page = 'home';
        this.pageIndex = 0;
        this.menuItems = [];
        if (this.state) this.config = this.state.config;
    }

    async loadLists() {
        const results = await Promise.allSettled([
            this.request('/service_logos'), this.request('/macros'), this.request('/audio/playlists'),
        ]);
        const [logos, macros, playlists] = results.map(result => result.status === 'fulfilled' ? result.value.items || [] : []);
        this.lists = {
            logos: logos.map(value => ({ value: value.uuid, label: value.name })),
            macros: macros.map(value => ({ value: value.name, label: value.name })),
            playlists: playlists.map(value => ({ value, label: value })),
        };
        const basicLogo = this.lists.logos.find(value => value.label.toLowerCase() === 'basic service logo');
        if (basicLogo) {
            for (const key of ['service_logo', 'testimony_logo']) {
                if (!this.selections()[key]) await this.saveSelection(key, basicLogo.value);
            }
        }
        const presentation = this.lists.macros.find(value => value.label === 'Presentation Macro');
        if (presentation && !this.selections().macro) await this.saveSelection('macro', presentation.value);
        if (results.every(result => result.status === 'rejected')) throw new Error('Lists unavailable');
    }

    async open(page, playlist = '') {
        let items;
        this.menuError = '';
        if (page === 'tracks') {
            try {
                const data = await this.request(`/audio/tracks?playlist=${encodeURIComponent(playlist)}`);
                items = (data.items || []).map(track => item(padName(track), 'play_track', {
                    playlist, track, icon: 'audio', color: '#292638',
                }));
            } catch {
                items = [];
                this.menuError = 'Check ProPresenter';
            }
        } else if (page === 'settings') {
            items = [
                item('Refresh Lists', 'refresh'), item('Test Hub', 'test'),
                item('Auto-show', 'auto_show'), item('Clicker Can Present', 'clicker'),
                item('Focus Time', 'focus'), item('PTZ Auto-track', 'tracking'),
            ];
        } else if (page === 'status') {
            items = this.statusTiles();
        } else {
            await this.loadLists();
            const source = page === 'macro_picker' ? this.lists.macros : page === 'pads' ? this.lists.playlists : this.lists.logos;
            items = source.map(value => item(value.label, page === 'pads' ? 'open_playlist' : 'select', {
                value: value.value, selection: PICKERS[page], icon: page === 'pads' ? 'folder' : page === 'macro_picker' ? 'macro' : 'logo',
                color: page === 'pads' ? '#292638' : page === 'macro_picker' ? '#302b40' : page === 'testimony_picker' ? '#203a3c' : '#223346',
            }));
        }
        this.page = page;
        this.playlist = playlist;
        this.menuItems = items;
        this.pageIndex = 0;
    }

    statusTiles() {
        const statuses = new Map((this.connected ? this.state?.integrations || [] : []).map(value => [value.name, value.status]));
        const tile = (label, subtitle, icon = 'status', health = '') => item(label, 'info', {subtitle, icon, health, statusTile:true, color:'#2c323c'});
        const health = value => /^(connected|online|ready)$/i.test(value || '') ? 'good' : /offline|failed|error/i.test(value || '') ? 'bad' : 'neutral';
        return [
            tile('Hub', this.connected ? 'Connected' : 'Offline', 'status', this.connected ? 'good' : 'bad'),
            tile('ProPresenter', statuses.get('ProPresenter') || 'Unknown', 'slides', health(statuses.get('ProPresenter'))),
            tile('OBS', statuses.get('OBS') || 'Unknown', 'camera', health(statuses.get('OBS'))),
            tile('Current Scene', this.connected ? this.state?.obsScene || 'Unknown' : 'Unknown', 'camera', 'neutral'),
            tile('PTZ Tracking', !this.connected ? 'Unknown' : this.state?.tracking?.enabled ? 'ON' : this.state?.tracking?.requested ? 'Starting' : this.state?.tracking?.state === 'blocked' ? 'Blocked' : 'OFF', 'tracking', !this.connected ? 'neutral' : this.state?.tracking?.enabled ? 'good' : this.state?.tracking?.state === 'blocked' ? 'bad' : 'neutral'),
            tile('Last Action', this.lastResult, 'history', this.lastError ? 'bad' : 'neutral'),
        ];
    }

    statusLines() {
        const statuses = new Map((this.state?.integrations || []).map(value => [value.name, value.status]));
        const tracking = this.state?.tracking;
        return [
            `Hub ${this.connected ? 'Connected' : 'Offline'}`,
            `ProPresenter ${statuses.get('ProPresenter') || 'Unknown'}`,
            `OBS ${statuses.get('OBS') || 'Unknown'}`,
            `Scene ${this.state?.obsScene || 'Unknown'}`,
            `PTZ ${tracking?.enabled ? 'ON' : tracking?.requested ? 'Starting' : 'OFF'} ${tracking?.message || ''}`,
            this.lastResult,
        ];
    }

    cells() {
        if (!this.config) return Array.from({ length: 36 }, (_, index) => item(index === 0 ? 'Hub Offline' : '', 'blank'));
        let cells;
        if (this.page === 'home') {
            cells = this.config.slots.map(value => ({ ...value }));
        } else {
            if (this.page === 'status') this.menuItems = this.statusTiles();
            const slice = this.menuItems.slice(this.pageIndex * PAGE_SIZE, (this.pageIndex + 1) * PAGE_SIZE);
            cells = Array.from({ length: 36 }, (_, index) => slice[index] || item('', 'blank', {color:'#151a21'}));
            const pageCount = Math.max(1, Math.ceil(this.menuItems.length / PAGE_SIZE));
            cells[27] = item('Back', 'back', {icon:'back', color:'#222c39'});
            cells[28] = item('Home', 'home', {icon:'home', color:'#222c39'});
            cells[29] = item('Previous', this.pageIndex > 0 ? 'previous' : 'info', {icon:'previous',color:'#222c39',disabled:this.pageIndex === 0});
            cells[30] = item('Next', this.pageIndex < pageCount - 1 ? 'next' : 'info', {icon:'next',color:'#222c39',disabled:this.pageIndex >= pageCount - 1});
            cells[31] = item(MENU_NAMES[this.page], 'info', {icon:this.page === 'macro_picker' ? 'macro' : 'status',color:'#2c323c',subtitle:`Page ${this.pageIndex + 1} of ${pageCount}`});
            const selection = PICKERS[this.page];
            if (selection) {
                const values = selection === 'macro' ? this.lists.macros : this.lists.logos;
                const name = values.find(value => value.value === this.selections()[selection])?.label || 'None selected';
                cells[32] = item(selection === 'macro' ? 'Selected Macro' : 'Selected Logo', 'info', {icon:selection === 'macro' ? 'macro' : 'logo',color:'#2c323c',subtitle:name});
            }
            cells[34] = item('Refresh', 'refresh_menu', {icon:'refresh',color:'#222c39'});
            if (['pads', 'tracks'].includes(this.page)) {
                const pages = Math.max(1, Math.ceil(this.menuItems.length / PAGE_SIZE));
                cells[27] = item(this.page === 'tracks' ? 'Playlists' : 'Back', 'back', {icon:'back', color:'#222c39'});
                cells[28] = item('Home', 'home', {icon:'home', color:'#222c39'});
                cells[29] = item('Previous', this.pageIndex > 0 ? 'previous' : 'info', {icon:'previous', color:'#222c39', disabled:this.pageIndex === 0});
                cells[30] = item('Next', this.pageIndex < pages - 1 ? 'next' : 'info', {icon:'next', color:'#222c39', disabled:this.pageIndex >= pages - 1});
                cells[31] = item('Clear Music', 'clear_pads', {icon:'audio_clear', color:'#602a39'});
                cells[32] = item(this.page === 'tracks' ? this.playlist : 'Pad Playlists', 'info', {icon:'audio', color:'#2c323c', subtitle:`Page ${this.pageIndex + 1} of ${pages}`});
                cells[33] = item('Now Playing', 'info', {icon:'audio', color:'#2c323c', subtitle:this.nowPlaying || 'No audio reported'});
                cells[34] = item('Refresh', 'refresh_audio', {icon:'refresh', color:'#222c39'});
                cells[35] = item('', 'blank', {color:'#151a21'});
            }
            if (!this.menuItems.length) cells[0] = item(this.menuError ? 'Tracks unavailable' : 'No items', 'info', {icon:'status',color:'#2c323c',subtitle:this.menuError || ''});
        }
        return cells.map((cell, index) => {
            let subtitle = cell.subtitle || '';
            if (cell.command === 'open_playlist') subtitle = this.selections().playlist === cell.value ? 'Selected playlist' : 'Open playlist';
            if (cell.command === 'play_track') subtitle = 'Tap to play';
            const selections = this.selections();
            if (['service_logo', 'logo_clear', 'testimonies', 'macro'].includes(cell.command)) {
                const key = cell.command === 'testimonies' ? 'testimony_logo' : cell.command === 'macro' ? 'macro' : 'service_logo';
                const values = key === 'macro' ? this.lists.macros : this.lists.logos;
                subtitle = values.find(value => value.value === (this.preview[key] ?? selections[key]))?.label || (key === 'macro' ? (this.preview[key] ?? selections[key]) : '') || 'Choose item';
            }
            const toggle = { auto_show: this.state?.autoShow, clicker: this.state?.clicker, focus: this.state?.focus?.enabled };
            if (Object.hasOwn(toggle, cell.command)) subtitle = toggle[cell.command] === undefined ? 'Unknown' : toggle[cell.command] ? 'ON' : 'OFF';
            if (cell.command === 'tracking') {
                const tracking = this.state?.tracking;
                subtitle = !tracking ? 'Unknown' : tracking.enabled ? 'ON' : tracking.requested ? 'Starting' : 'OFF';
                if (!tracking?.enabled && !tracking?.requested && tracking?.state === 'blocked') subtitle = 'Blocked';
            }
            const chosen = cell.command === 'select' && selections[cell.selection] === cell.value;
            if (cell.command === 'select') subtitle = chosen ? 'Selected' : 'Tap to choose';
            if (this.busy && !['blank', 'info'].includes(cell.command)) subtitle = 'Working';
            if (!this.connected && cell.command !== 'blank' && !cell.statusTile) subtitle = 'Hub Offline';
            if (this.lastError && this.page === 'home' && index === this.lastPressed) subtitle = 'Check outputs';
            return { ...cell, subtitle, chosen, styles:this.config?.styles, menuStyle:this.page !== 'home' };
        });
    }

    async saveSelection(key, value) {
        const config = await this.request('/api/stream-deck/config', {
            revision: this.state.config.revision, selections: { [key]: value },
        });
        this.state.config = config;
        // Keep the current layout stable inside a menu.
    }

    async chosen(key) {
        await this.loadLists();
        const value = this.preview[key] ?? this.selections()[key];
        const list = key === 'macro' ? this.lists.macros : this.lists.logos;
        if (!value || !list.some(entry => entry.value === value)) throw new Error(`Choose ${key === 'macro' ? 'macro' : 'logo'} first`);
        if (this.preview[key] !== undefined) {
            await this.saveSelection(key, value);
            delete this.preview[key];
        }
        return value;
    }

    async execute(cell) {
        const command = cell.command;
        if (command === 'home' || command === 'back') {
            if (command === 'back' && this.page === 'tracks') return this.open('pads');
            this.home();
            return;
        }
        if (command === 'previous') {
            this.pageIndex = Math.max(0, this.pageIndex - 1);
            return;
        }
        if (command === 'next') {
            this.pageIndex = Math.min(Math.max(0, Math.ceil(this.menuItems.length / PAGE_SIZE) - 1), this.pageIndex + 1);
            return;
        }
        if (['service_picker', 'testimony_picker', 'macro_picker', 'pads', 'settings', 'status'].includes(command)) return this.open(command);
        if (command === 'select') {
            await this.saveSelection(cell.selection, cell.value);
            delete this.preview[cell.selection];
            this.lastResult = `Selected ${cell.label}`;
            this.home();
            return;
        }
        if (command === 'open_playlist') {
            await this.saveSelection('playlist', cell.value);
            return this.open('tracks', cell.value);
        }
        if (['refresh_audio', 'refresh_menu'].includes(command)) {
            const previousPage = this.pageIndex;
            await this.open(this.page, this.playlist);
            this.pageIndex = Math.min(previousPage, Math.max(0, Math.ceil(this.menuItems.length / PAGE_SIZE) - 1));
            return;
        }
        if (command === 'refresh') {
            await this.loadLists();
            this.lastResult = 'Lists refreshed';
            return;
        }
        if (command === 'test') {
            await this.request('/health');
            this.lastResult = 'Hub connected';
            return;
        }
        let result;
        if (PRESETS.has(command) || ['camera_clear', 'logo_clear'].includes(command)) {
            const preset = { camera_clear: 'camera', logo_clear: 'service_logo' }[command] || command;
            const payload = { preset };
            if (['service_logo', 'testimonies'].includes(preset)) payload.service_logo_uuid = await this.chosen(preset === 'testimonies' ? 'testimony_logo' : 'service_logo');
            const clear = command.endsWith('_clear');
            if (clear) payload.clearslide = true;
            result = await this.request(`/preset${clear ? '?clearslide=true' : ''}`, payload);
        } else if (command === 'macro') {
            const name = await this.chosen('macro');
            result = await this.request('/macro', { macro_name: name, name });
        } else if (command === 'play_track') {
            result = await this.request('/audio/trigger', { playlist: cell.playlist, track: cell.track });
        } else if (command === 'clear_pads') {
            result = await this.request('/audio/clear', {});
        } else if (['auto_show', 'clicker', 'focus'].includes(command)) {
            const route = { auto_show: '/auto-show', clicker: '/clicker-presentation-activation', focus: '/presentation-focus-time' }[command];
            const current = await this.request(route);
            result = await this.request(route, { enabled: !current.enabled });
        } else if (command === 'tracking') {
            const current = await this.request('/api/camera/subject-tracking');
            result = await this.request('/api/camera/subject-tracking', { enabled: !(current.enabled || current.requested) });
        } else if (command.startsWith('endpoint:')) {
            return this.executeEndpoint(command.slice(9), cell.inputs || {});
        } else {
            throw new Error('Unknown action');
        }
        if (result?.ok === false) throw new Error('Cue incomplete. Check outputs.');
        this.lastResult = command === 'tracking' && result?.requested && !result?.enabled ? 'PTZ tracking starting' : `${cell.label} · Sent`;
    }

    async executeEndpoint(key, inputs) {
        const catalog = await this.request('/admin/endpoints');
        const endpoint = catalog.items.find(value => value.key === key && value.enabled);
        if (!endpoint) throw new Error('Endpoint unavailable');
        const data = {};
        for (const input of endpoint.inputs || []) if (input.default !== '') data[input.name] = input.default;
        for (const rule of endpoint.match_rules || []) if (rule.operator === 'equals') data[rule.input_name] = rule.value;
        Object.assign(data, inputs);
        const route = endpoint.route.replace(/\{(\w+)(?::\w+)?\}/g, (_match, name) => {
            if (data[name] === undefined) throw new Error(`Missing ${name}`);
            return encodeURIComponent(data[name]);
        });
        const methods = endpoint.allowed_methods || [];
        let result;
        if (methods.includes('POST')) result = await this.request(route, data);
        else if (methods.includes('GET')) result = await this.request(`${route}?${new URLSearchParams(data)}`);
        else throw new Error('Endpoint requires an unsupported method');
        if (result?.ok === false) throw new Error('Cue incomplete. Check outputs.');
        this.lastResult = `${endpoint.name} · Sent`;
    }

    async perform(operation) {
        if (this.busy || !this.connected) return;
        this.busy = true;
        this.changed();
        try {
            await operation();
            this.lastError = false;
        } catch (error) {
            this.lastResult = failureMessage(error.message);
            this.lastError = true;
        } finally {
            this.statusIndex = 5;
            this.busy = false;
            await this.refresh();
            this.changed();
        }
    }

    async press(index) {
        // Capture the displayed action before any await or page change.
        const cell = this.cells()[index];
        if (!cell || ['blank', 'info'].includes(cell.command)) return;
        if (this.busy || !this.connected) return;
        this.lastPressed = index;
        await this.perform(() => this.execute(cell));
    }

    dialCommand(index) {
        return this.config?.dials?.[index];
    }

    async rotate(index, ticks) {
        if (!this.connected || this.busy || !Number.isFinite(ticks)) return;
        const command = this.dialCommand(index);
        if (!command || command === 'blank') return;
        if (command === 'focus') {
            const current = this.preview.focus ?? this.state?.focus?.debounceSeconds ?? 10;
            this.preview.focus = Math.max(0, Math.min(3600, current + ticks * 0.5));
        } else if (command === 'status') {
            const length = this.statusLines().length;
            this.statusIndex = ((this.statusIndex + ticks) % length + length) % length;
        } else {
            if (!this.lists.logos.length && !this.lists.macros.length && !this.lists.playlists.length) {
                await this.perform(() => this.loadLists());
            }
            const list = command === 'macro' ? this.lists.macros : command === 'playlist' ? this.lists.playlists : this.lists.logos;
            if (!list.length) return;
            const value = this.preview[command] ?? this.selections()[command];
            const current = Math.max(0, list.findIndex(entry => entry.value === value));
            this.preview[command] = list[((current + ticks) % list.length + list.length) % list.length].value;
        }
        this.changed();
    }

    async push(index) {
        const command = this.dialCommand(index);
        if (!command || command === 'blank') return;
        await this.perform(async () => {
            if (command === 'focus') {
                const seconds = this.preview.focus ?? this.state?.focus?.debounceSeconds;
                if (!Number.isFinite(seconds)) throw new Error('Focus Time unavailable');
                await this.request('/presentation-focus-time', { debounceSeconds: seconds });
                this.lastResult = `Focus Time ${seconds}s · Saved`;
            } else if (command === 'status') {
                await this.open('status');
            } else if (command === 'playlist') {
                const value = this.preview.playlist ?? this.selections().playlist;
                if (!value) return this.open('pads');
                await this.saveSelection('playlist', value);
                await this.open('tracks', value);
            } else if (DIAL_PICKERS[command]) {
                const value = this.preview[command];
                if (value) {
                    await this.saveSelection(command, value);
                    this.lastResult = `${command} selected`;
                    delete this.preview[command];
                } else {
                    await this.open(DIAL_PICKERS[command]);
                }
            }
        });
    }

    async touch(index) {
        const command = this.dialCommand(index);
        if (!command || command === 'blank') return;
        if (DIAL_PICKERS[command]) await this.perform(() => this.open(DIAL_PICKERS[command]));
        else if (command === 'status') await this.perform(() => this.open('status'));
        else await this.push(index);
    }

    feedback(index) {
        const command = this.dialCommand(index) || ['service_logo', 'testimony_logo', 'macro', 'focus', 'blank', 'blank'][index];
        if (command === 'blank') return { title: '', value: '', hint: '' };
        const title = { service_logo: 'Service Logo', testimony_logo: 'Testimony Logo', macro: 'Macro', focus: 'Focus Time', playlist: 'Pad Playlist', status: 'Status' }[command] || 'Select';
        if (!this.connected) return { title, value: 'Offline · reconnecting' };
        if (command === 'focus') return { title, value: `${this.preview.focus ?? this.state.focus?.debounceSeconds ?? '—'} sec` };
        if (command === 'status') return { title: this.page === 'home' ? title : `${MENU_NAMES[this.page]} · ${this.pageIndex + 1}`, value: this.statusLines()[this.statusIndex] };
        const list = command === 'macro' ? this.lists.macros : command === 'playlist' ? this.lists.playlists : this.lists.logos;
        const value = this.preview[command] ?? this.selections()[command];
        return { title, value: list.find(entry => entry.value === value)?.label || value || 'Tap to choose' };
    }
}

const escapeXml = value => String(value).replace(/[<>&"']/g, character => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;', "'": '&apos;' }[character]));
function lines(value, width, limit) {
    const words = String(value || '').split(/\s+/);
    const result = [''];
    for (const word of words) {
        const last = result.length - 1;
        if (result[last] && (result[last] + ' ' + word).length > width) result.push(word);
        else result[last] += (result[last] ? ' ' : '') + word;
    }
    return result.slice(0, limit).map(line => line.length > width + 3 ? `${line.slice(0, width)}…` : line);
}
export function keyImage(cell) {
    const command = cell.command;
    const combined = ['camera_clear', 'logo_clear'].includes(command);
    const clearing = ['clear_slide', 'clear_pads'].includes(command);
    const selected = ['service_logo', 'testimonies', 'macro', 'logo_clear', 'open_playlist'].includes(command) || (command === 'info' && !!cell.subtitle);
    const toggle = ['auto_show', 'clicker', 'focus', 'tracking'].includes(command);
    const gold = ['stream_beginning', 'ending_stream', 'nsc_setup'].includes(command);
    const purple = ['service_logo', 'testimonies', 'logo_clear', 'macro', 'pads', 'open_playlist', 'play_track'].includes(command);
    const neutral = command === 'status' || cell.statusTile;
    const selectorAccent = {service_logo:'#79c4ff',testimony_logo:'#71d0ca',macro:'#bb9bed'}[cell.selection];
    let accent = cell.health === 'good' ? '#7bd8ac' : cell.health === 'bad' ? '#ff95a6' : selectorAccent || (cell.disabled ? '#697383' : clearing ? '#ff95a6' : gold ? '#ffc354' : neutral ? '#b7c1cf' : purple ? '#c1a2f3' : toggle ? '#7bd8ac' : '#79c4ff');
    const group = cell.selection || (clearing ? 'clear' : gold ? 'gold' : neutral ? 'neutral' : toggle ? 'toggle' : command === 'testimonies' ? 'testimony_logo' : ['service_logo','logo_clear'].includes(command) ? 'service_logo' : purple ? 'macro' : 'cue');
    const style = cell.styles?.[group];
    const configuredAccent = cell.accent || style?.accent;
    if (!cell.health && !cell.disabled && /^#[0-9a-f]{6}$/i.test(configuredAccent || '')) accent = configuredAccent;
    const fallback = command === 'blank' ? '#151a21' : clearing ? '#602a39' : gold ? '#3a3020' : neutral ? '#2c323c' : purple ? '#292638' : '#222c39';
    const background = cell.menuStyle && /^#[0-9a-f]{6}$/i.test(style?.background || '') ? style.background : /^#[0-9a-f]{6}$/i.test(cell.color) ? cell.color : fallback;
    const label = cell.label;
    const labelLines = lines(label, 13, 3);
    const status = ['ON', 'OFF', 'Starting', 'Blocked', 'Unknown'].includes(cell.subtitle) && toggle;
    const displaySelection = command === 'macro' && String(cell.subtitle).length > 20 ? String(cell.subtitle).replace(/ Macro$/, '') : cell.subtitle;
    const subtitle = status ? [] : lines(displaySelection, 20, 2).filter(Boolean);
    const text = (value, y, size, color = cell.disabled ? '#758293' : '#f3f7fc', weight = 600) => `<text x="72" y="${y}" text-anchor="middle" fill="${color}" font-family="Arial,sans-serif" font-weight="${weight}" font-size="${size}">${escapeXml(value)}</text>`;
    const defaultIcon = { stream_beginning:'broadcast', ending_stream:'broadcast_stop', nsc_setup:'setup', camera_clear:'camera', logo_clear:'logo', clear_pads:'audio_clear', clear_slide:'clear', testimonies:'testimonies', focus:'focus', clicker:'clicker', auto_show:'toggle', pads:'audio' }[command] || 'cue';
    const iconName = cell.icon || defaultIcon;
    const size = selected ? 62 : toggle ? 68 : 76;
    const cy = selected ? 31 : toggle ? 37 : combined ? 43 : 40;
    let symbol = NEW_ICONS[iconName] || NEW_ICONS.cue;
    if (iconName === 'toggle' && cell.subtitle === 'OFF') symbol = symbol.replace('cx="68"', 'cx="32"');
    const icon = `<g data-icon="${iconName}" color="${accent}" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" transform="translate(${72-size/2} ${cy-size/2}) scale(${size/100})">${symbol}</g>`;
    let content = '';
    if (command !== 'blank') {
        content += `<rect x="0" y="0" width="144" height="4" fill="${accent}"/>${command === 'play_track' || command === 'select' || cell.statusTile ? '' : icon}`;
        const labelY = selected ? 79 : toggle ? 88 : 98;
        const labelStep = selected || toggle ? 17 : 21;
        const labelSize = selected || toggle ? 17 : labelLines.length > 2 ? 16 : 20;
        if (command === 'select' || cell.statusTile) {
            const symbolSize = cell.statusTile ? 45 : 43;
            content += `<g data-icon="${iconName}" color="${accent}" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" transform="translate(${72-symbolSize/2} 7) scale(${symbolSize/100})">${symbol}</g>`;
            const names = lines(label, 18, 3);
            const fontSize = names.some(value => value.length > 14) ? 14 : 17;
            if (cell.statusTile) {
                content += text(label, 72, 16);
                content += lines(cell.subtitle, 19, 3).map((value, i) => text(value, 94 + i * 17, 14, accent, 500)).join('');
            } else {
                content += names.map((value, i) => text(value, 67 + i * 18, fontSize)).join('');
                if (cell.chosen) content += `<rect x="25" y="119" width="94" height="21" rx="5" fill="#285641"/>${text('✓ Selected', 134, 12, '#a5f0c9')}`;
                else content += text('Tap to choose', 134, 11, '#c0cede', 500);
            }
        } else if (command === 'play_track') {
            const note = String(label).match(/^([A-G](?:#|b|♯|♭)?)(?=$|[\s(_-])/i);
            if (note) {
                content += text(note[1], 75, 49, accent);
                const detail = String(label).slice(note[0].length).replace(/^[\s(_-]+|[)\s]+$/g, '');
                content += lines(detail, 17, 2).map((value, i) => text(value, 99 + i * 15, 14)).join('');
            } else content += lines(label, 13, 3).map((value, i) => text(value, 56 + i * 23, 19)).join('');
        } else content += labelLines.map((value, i) => text(value, labelY + i * labelStep, labelSize)).join('');
        if (command === 'select' || cell.statusTile) {
            // Picker and status tiles render their own names and state above.
        } else if (status) {
            const on = cell.subtitle === 'ON';
            content += `<rect x="42" y="119" width="60" height="21" rx="5" fill="${on ? '#285641' : '#151c25'}"/>${text(cell.subtitle, 134, 13, on ? '#a5f0c9' : '#c5ceda')}`;
        } else if (subtitle.length) {
            const y = combined ? 105 : selected ? 116 : 127;
            content += subtitle.map((value, i) => text(value, y + i * 13, selected ? 11.5 : 11, '#c0cede', 500)).join('');
        }
        if (combined) content += `<g data-role="clear-band"><rect x="0" y="121" width="144" height="23" fill="#653041"/>${text('+ Clear Slide', 137, 13, '#ffc3ce')}</g>`;
    }
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144"><title>${escapeXml(cell.label || '')}${cell.subtitle ? ' — '+escapeXml(cell.subtitle) : ''}</title><rect width="144" height="144" rx="12" fill="${background}"/>${content}</svg>`;
    return `data:image/svg+xml;base64,${Buffer.from(svg).toString('base64')}`;
}

export function padName(value) {
    return String(value).replace(/\.(?:wav|mp3|aif|aiff|m4a|flac|ogg)$/i, '');
}

const NEW_ICONS = {
    history:'<path d="M15 35A37 37 0 1 1 13 65M15 12V35H39M50 29V53L67 65"/>',
    back:'<path d="M50 18L18 50 50 82M20 50H88"/>',
    home:'<path d="M9 47L50 12 91 47M23 38V88H77V38M42 88V62H58V88"/>',
    previous:'<path d="M65 14L30 50 65 86"/>',
    next:'<path d="M35 14L70 50 35 86"/>',
    refresh:'<path d="M82 38A35 35 0 1 0 84 64M82 11V38H55"/>',
    cue:'<path d="M35 16L80 50 35 84Z" fill="currentColor" stroke="none"/>',
    broadcast:'<path d="M21 10Q-5 50 21 90M36 25Q19 50 36 75M79 10Q105 50 79 90M64 25Q81 50 64 75" stroke-width="9"/><path d="M43 33L63 50 43 67Z" fill="currentColor" stroke="none"/>',
    broadcast_stop:'<path d="M21 10Q-5 50 21 90M36 25Q19 50 36 75M79 10Q105 50 79 90M64 25Q81 50 64 75" stroke-width="9"/><rect x="40" y="39" width="22" height="22" rx="3" fill="currentColor" stroke="none"/>',
    camera:'<rect x="10" y="24" width="54" height="50" rx="8" fill="currentColor" stroke="none"/><path d="M64 38L92 22V77L64 61Z" fill="currentColor" stroke="none"/>',
    slides:'<rect x="10" y="14" width="80" height="62" rx="5"/><path d="M24 33H76M24 47H67M50 76V90M33 90H67"/>',
    folder:'<path d="M8 24H40L49 35H92V84H8Z" fill="currentColor" stroke="none"/>',
    clear:'<path d="M24 24L76 76M76 24L24 76" stroke-width="10"/>',
    toggle:'<rect x="8" y="28" width="84" height="44" rx="22"/><circle cx="68" cy="50" r="13" fill="currentColor" stroke="none"/>',
    tracking:'<path d="M12 31V12H31M69 12H88V31M88 69V88H69M31 88H12V69"/><circle cx="50" cy="37" r="11"/><path d="M29 72Q30 51 50 53Q70 51 71 72"/>',
    audio:'<path d="M36 17V75M36 25L79 15V64"/><ellipse cx="23" cy="77" rx="14" ry="10" fill="currentColor" stroke="none"/><ellipse cx="66" cy="66" rx="14" ry="10" fill="currentColor" stroke="none"/>',
    audio_clear:'<path d="M12 39H28L49 20V80L28 61H12Z"/><path d="M65 35L90 65M90 35L65 65" stroke-width="7"/>',
    logo:'<path d="M24 48L50 28 76 48V88H24ZM50 28V7M40 16H60M42 88V65H58V88M15 51L50 24 85 51"/>',
    testimonies:'<path d="M8 13H73V61H30L12 78V61H8ZM38 72H69L86 87V72H92V35H84M23 30H58M23 43H48"/>',
    macro:'<path d="M56 5L19 57H46L39 95 83 39H57L67 5Z" fill="currentColor" stroke="none"/>',
    status:'<circle cx="50" cy="50" r="38"/><path d="M50 44V72M50 27V30" stroke-width="7"/>',
    setup:'<path d="M12 24H88M12 50H88M12 76H88"/><circle cx="34" cy="24" r="9" fill="#3a3020"/><circle cx="67" cy="50" r="9" fill="#3a3020"/><circle cx="43" cy="76" r="9" fill="#3a3020"/>',
    focus:'<circle cx="50" cy="56" r="32"/><path d="M37 8H63M50 8V23M73 29L82 20M50 39V58L64 67"/>',
    clicker:'<path d="M22 11L24 86 43 66 58 91 72 83 57 58 83 54Z"/>',
};

export function stripSurface(command, styles = {}) {
    const palette = { service_logo: ['#223346','#79c4ff'], testimony_logo: ['#203a3c','#71d0ca'], macro: ['#302b40','#bb9bed'], focus: ['#3a3020','#ffc354'] };
    const custom = styles?.[command];
    const tint = custom && [custom.background,custom.accent].every(value => /^#[0-9a-f]{6}$/i.test(value)) ? [custom.background,custom.accent] : palette[command];
    const blank = !command || command === 'blank';
    const bg = blank ? '#171c24' : tint?.[0] || '#222b37';
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"><rect width="200" height="100" fill="${bg}"/>${tint ? `<rect width="200" height="3" fill="${tint[1]}"/>` : ''}${!blank ? '<rect x="199" width="1" height="100" fill="#394452"/>' : ''}</svg>`;
    return `data:image/svg+xml;base64,${Buffer.from(svg).toString('base64')}`;
}


export function dialText(feedback) {
    let value = String(feedback.value || '');
    // The header already identifies a macro; keep the distinguishing variant visible.
    if (feedback.title === 'Macro' && value.length > 18) value = value.replace(/ Macro$/, '');
    const wrapped = lines(value, 18, 100);
    const first = wrapped[0] || '';
    let second = wrapped[1] || '';
    if (wrapped.length > 2) second = second.slice(0, 17) + '…';
    return { value: first, valueDetail: second };
}
