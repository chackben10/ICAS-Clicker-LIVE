// Run the shipped plugin through Elgato's event entry point without sockets or hardware.
const calls = [];
const state = {
    config: {
        revision: 0, slots: Array.from({length: 36}, (_, i) => ({command: i === 0 ? 'camera' : 'blank', label: i === 0 ? 'Camera' : '', color: '#174a70', icon: 'camera'})),
        dials: ['service_logo','testimony_logo','macro','focus','playlist','status'],
        selections: {service_logo:'',testimony_logo:'',macro:'',playlist:''},
    },
    autoShow: false, clicker: true, focus: {enabled:true,debounceSeconds:10},
    tracking: {enabled:false,requested:false}, integrations: [],
};
globalThis.fetch = async (url, options) => {
    calls.push({path:url.pathname,method:options.method,body:options.body ? JSON.parse(options.body) : undefined});
    const result = url.pathname === '/api/stream-deck/state' ? state : url.pathname === '/preset' ? {ok:true} : url.pathname === '/api/stream-deck/input' ? {received:true,testMode:false} : url.pathname === '/api/stream-deck/input-result' ? {ok:true} : {items:[]};
    return new Response(JSON.stringify(result),{status:200});
};
class Socket extends EventTarget {
    static OPEN = 1;
    readyState = 1;
    messages = [];
    constructor(url) {
        super();
        if (url !== 'ws://127.0.0.1:12345') throw Error('Unexpected SDK host');
        queueMicrotask(() => this.dispatchEvent(new Event('open')));
    }
    incoming(data) { this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(data)})); }
    send(raw) {
        const message = JSON.parse(raw);
        this.messages.push(message);
        if (message.event === 'getGlobalSettings') {
            queueMicrotask(() => this.incoming({event:'didReceiveGlobalSettings',payload:{settings:{}}}));
            setTimeout(() => {
                for (const [context,controller,slot] of [['key','Keypad',0],['dial','Encoder',3]]) {
                    this.incoming({event:'willAppear',context,device:'deck',payload:{controller,settings:{slot}}});
                }
                this.incoming({event:'keyDown',context:'key',payload:{}});
                this.incoming({event:'keyUp',context:'key',payload:{}});
            },20);
            setTimeout(() => {
                const output = {keyTitleCleared:this.messages.some(value=>value.event==='setTitle' && value.context==='key' && value.payload.title===''),dialTitleNamed:this.messages.some(value=>value.event==='setTitle' && value.context==='dial' && value.payload.title.startsWith('Focus Time')),calls,registered:this.messages.some(value=>value.event === 'registerPlugin' && value.uuid === 'fixture'),renderedKey:this.messages.some(value=>value.event==='setImage'),renderedStrip:this.messages.some(value=>value.event==='setFeedback')};
                process.stdout.write(JSON.stringify(output)+'\n');
                this.dispatchEvent(new Event('close'));
            },100);
        }
    }
}
globalThis.WebSocket = Socket;
