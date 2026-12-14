import { byId, setupControls, transport } from './controls.mjs';
const link = transport(true);
const controls = setupControls(link);
const status = byId('connection');
byId('controls').inert = true;
let latest;
const token = location.hash.slice(1);
if (token) {
    try {
        await link.send('pair/claim', {token});
        history.replaceState(null, '', location.pathname);
    } catch (error) {
        status.textContent = error.message;
    }
}
function showState(state) {
    if (latest?.epoch === state.epoch && state.rev < latest.rev) return;
    latest = state;
    const allowed = ['connected','reconnecting'].includes(state.phone);
    controls.render(state, allowed);
    status.textContent = allowed ? 'Пульт подключён' : 'Подтверди подключение на компьютере';
}

link.connect(showState, message => {
    if (message === 'На связи' && latest) {
        showState(latest);
        return;
    }
    status.textContent = message === 'Подключение завершилось' ? 'Отсканируй новый QR-код на компьютере' : message;
    if (message !== 'На связи') byId('controls').inert = true;
});
window.addEventListener('pagehide', event => { if (!event.persisted) link.close(); });
