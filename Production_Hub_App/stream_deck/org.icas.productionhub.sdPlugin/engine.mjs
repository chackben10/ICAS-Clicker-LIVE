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
        this.state = null;
        this.config = null;
        this.page = 'home';
        this.pageIndex = 0;
        this.menuItems = [];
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
        try {
            const previousTracking = this.state?.tracking;
            this.state = await this.request('/api/stream-deck/state');
            this.connected = true;
            if (!this.config || (this.page === 'home' && !this.busy)) this.config = this.state.config;
            if (previousTracking?.requested && !previousTracking.enabled && !this.state.tracking.requested && !this.state.tracking.enabled) {
                this.lastResult = this.state.tracking.message || 'PTZ tracking is OFF';
                this.statusIndex = 4;
            }
            if (this.page === 'tracks') {
                try {
                    const active = await this.request('/audio/active');
                    this.nowPlaying = String(active).match(/^item:\s*(.+)$/im)?.[1] || '—';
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
        if (results.every(result => result.status === 'rejected')) throw new Error('Lists unavailable');
    }

    async open(page, playlist = '') {
        let items;
        if (page === 'tracks') {
            const data = await this.request(`/audio/tracks?playlist=${encodeURIComponent(playlist)}`);
            items = (data.items || []).map(track => item(String(track).replace(/\.[^/.]+$/, ''), 'play_track', {
                playlist, track, icon: 'audio',
            }));
        } else if (page === 'settings') {
            items = [
                item('Refresh Lists', 'refresh'), item('Test Hub', 'test'),
                item('Auto-show', 'auto_show'), item('Clicker Can Present', 'clicker'),
                item('Focus Time', 'focus'), item('PTZ Auto-track', 'tracking'),
            ];
        } else if (page === 'status') {
            items = this.statusLines().map(label => item(label, 'info', { icon: 'status' }));
        } else {
            await this.loadLists();
            const source = page === 'macro_picker' ? this.lists.macros : page === 'pads' ? this.lists.playlists : this.lists.logos;
            items = source.map(value => item(value.label, page === 'pads' ? 'open_playlist' : 'select', {
                value: value.value, selection: PICKERS[page], icon: page === 'pads' ? 'folder' : 'logo',
            }));
        }
        this.page = page;
        this.playlist = playlist;
        this.menuItems = items;
        this.pageIndex = 0;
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
            const slice = this.menuItems.slice(this.pageIndex * PAGE_SIZE, (this.pageIndex + 1) * PAGE_SIZE);
            cells = Array.from({ length: 36 }, (_, index) => slice[index] || item('', 'blank'));
            cells[27] = item('Back', 'back', { icon: 'folder' });
            cells[28] = item('Home', 'home', { icon: 'folder' });
            cells[29] = item('Previous', 'previous', { icon: 'folder' });
            cells[30] = item('Next', 'next', { icon: 'folder' });
            cells[31] = item(`${MENU_NAMES[this.page]} ${this.pageIndex + 1}/${Math.max(1, Math.ceil(this.menuItems.length / PAGE_SIZE))}`, 'info');
            if (this.page === 'tracks') cells[35] = item('Clear Pads', 'clear_pads', { color: '#8a2635', icon: 'clear' });
            if (!this.menuItems.length) cells[0] = item('No items', 'info');
        }
        return cells.map((cell, index) => {
            let subtitle = '';
            const selections = this.selections();
            if (['service_logo', 'logo_clear', 'testimonies', 'macro'].includes(cell.command)) {
                const key = cell.command === 'testimonies' ? 'testimony_logo' : cell.command === 'macro' ? 'macro' : 'service_logo';
                const values = key === 'macro' ? this.lists.macros : this.lists.logos;
                subtitle = values.find(value => value.value === selections[key])?.label || (key === 'macro' ? selections[key] : '') || 'Choose item';
            }
            const toggle = { auto_show: this.state?.autoShow, clicker: this.state?.clicker, focus: this.state?.focus?.enabled };
            if (Object.hasOwn(toggle, cell.command)) subtitle = toggle[cell.command] === undefined ? 'Unknown' : toggle[cell.command] ? 'ON' : 'OFF';
            if (cell.command === 'tracking') {
                const tracking = this.state?.tracking;
                subtitle = !tracking ? 'Unknown' : tracking.enabled ? 'ON' : tracking.requested ? 'Starting' : 'OFF';
                if (!tracking?.enabled && !tracking?.requested && tracking?.state === 'blocked') subtitle = 'Blocked';
            }
            if (cell.command === 'select' && selections[cell.selection] === cell.value) subtitle = '✓ Selected';
            if (this.busy && !['blank', 'info'].includes(cell.command)) subtitle = 'Working';
            if (!this.connected && cell.command !== 'blank') subtitle = 'Hub Offline';
            if (this.lastError && this.page === 'home' && index === this.lastPressed) subtitle = 'Check outputs';
            return { ...cell, subtitle };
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
        const value = this.selections()[key];
        const list = key === 'macro' ? this.lists.macros : this.lists.logos;
        if (!value || !list.some(entry => entry.value === value)) throw new Error(`Choose ${key === 'macro' ? 'macro' : 'logo'} first`);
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
            this.lastResult = `Selected ${cell.label}`;
            this.home();
            return;
        }
        if (command === 'open_playlist') {
            await this.saveSelection('playlist', cell.value);
            return this.open('tracks', cell.value);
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
        if (DIAL_PICKERS[command]) await this.perform(() => this.open(DIAL_PICKERS[command]));
        else if (command === 'status') await this.perform(() => this.open('status'));
        else await this.push(index);
    }

    feedback(index) {
        const command = this.dialCommand(index);
        if (!this.connected) return { title: 'Production Hub', value: 'Offline · reconnecting' };
        if (command === 'focus') return { title: 'Focus Time · push to save', value: `${this.preview.focus ?? this.state.focus?.debounceSeconds ?? '—'} sec` };
        if (command === 'status') return { title: this.page === 'home' ? 'Service' : `${MENU_NAMES[this.page]} · ${this.pageIndex + 1}`, value: this.statusLines()[this.statusIndex] };
        const list = command === 'macro' ? this.lists.macros : command === 'playlist' ? this.lists.playlists : this.lists.logos;
        const value = this.preview[command] ?? this.selections()[command];
        return { title: `${command?.replaceAll('_', ' ') || 'Select'} · push to save`, value: list.find(entry => entry.value === value)?.label || value || 'Tap to choose' };
    }
}

const ICONS = {
    cue: '<path d="M61 14L83 26 61 38Z"/>',
    camera: '<rect x="48" y="17" width="32" height="22" rx="3"/><path d="M80 22L94 15V41L80 34Z"/>',
    slides: '<rect x="49" y="14" width="46" height="28" rx="2" fill="none" stroke="white" stroke-width="3"/><path d="M56 22H87M56 30H80" stroke="white" stroke-width="3"/>',
    folder: '<path d="M48 17H67L73 23H96V43H48Z"/>',
    clear: '<path d="M60 15L86 41M86 15L60 41" stroke="white" stroke-width="5"/>',
    toggle: '<rect x="48" y="17" width="48" height="23" rx="12" fill="none" stroke="white" stroke-width="3"/><circle cx="82" cy="28" r="8"/>',
    tracking: '<path d="M48 25V14H60M84 14H96V25M96 33V44H84M60 44H48V33" fill="none" stroke="white" stroke-width="3"/><circle cx="72" cy="24" r="5"/><path d="M63 39Q63 28 72 29Q81 28 81 39Z"/>',
    audio: '<path d="M65 15V35M65 17L85 13V31" stroke="white" stroke-width="4"/><ellipse cx="58" cy="36" rx="8" ry="5"/><ellipse cx="78" cy="32" rx="8" ry="5"/>',
    logo: '<circle cx="72" cy="28" r="15" fill="none" stroke="white" stroke-width="3"/><path d="M62 28H82M72 18V38" stroke="white" stroke-width="3"/>',
    macro: '<path d="M72 12L55 30H70L64 45 89 24H74L80 12Z"/>',
    status: '<circle cx="72" cy="27" r="15" fill="none" stroke="white" stroke-width="3"/><path d="M72 24V37M72 17V20" stroke="white" stroke-width="4"/>',
};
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
    const background = /^#[0-9a-f]{6}$/i.test(cell.color) ? cell.color : '#243247';
    const label = lines(cell.label, 13, 3);
    const subtitle = lines(cell.subtitle, 17, 2);
    const text = (value, y, size) => `<text x="72" y="${y}" text-anchor="middle" fill="white" font-family="Arial,sans-serif" font-weight="600" font-size="${size}">${escapeXml(value)}</text>`;
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144"><rect width="144" height="144" rx="10" fill="${background}"/><g fill="white">${cell.command === 'blank' ? '' : ICONS[cell.icon] || ICONS.cue}</g>${label.map((value, i) => text(value, 65 + i * 18, 16)).join('')}${subtitle.map((value, i) => text(value, 121 + i * 14, 12)).join('')}</svg>`;
    return `data:image/svg+xml;base64,${Buffer.from(svg).toString('base64')}`;
}
