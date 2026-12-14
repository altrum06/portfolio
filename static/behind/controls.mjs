export const byId = id => document.getElementById(id);

export function transport(phone, initialToken = '') {
    let csrf = initialToken, ws, stopped = false, callback, status, timer;
    const suffix = phone ? '?device=phone' : '';
    async function send(path, payload) {
        const response = await fetch('/magic/' + path + suffix, {
            method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':csrf}, body:JSON.stringify(payload),
        });
        if (!response.ok) {
            const html = new DOMParser().parseFromString(await response.text(), 'text/html');
            throw new Error(html.querySelector('p')?.textContent || `Ошибка ${response.status}`);
        }
        const data = await response.json();
        if (data.state) callback?.(data.state);
        return data;
    }
    async function sync() {
        const response = await fetch('/magic/state' + suffix, {cache:'no-store'});
        if (!response.ok) throw new Error(response.status === 401 ? 'Подключение завершилось' : 'Сервер недоступен');
        const data = await response.json();
        csrf = data.csrf;
        callback?.(data.state);
    }
    async function connect(onState, onStatus) {
        callback = onState;
        status = onStatus;
        try {
            await sync();
            if (stopped) return;
            ws = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/magic/live${suffix}`);
            ws.onopen = () => status('На связи');
            ws.onmessage = event => callback(JSON.parse(event.data));
            ws.onclose = () => {
                if (stopped) return;
                status('Переподключение…');
                timer = setTimeout(() => connect(callback, status), 1200);
            };
        } catch (error) {
            status(error.message);
            if (!stopped) timer = setTimeout(() => connect(callback, status), 2800);
        }
    }
    function close() {
        stopped = true;
        clearTimeout(timer);
        ws?.close();
    }
    return {send, connect, close};
}

export function setupControls(link) {
    const controls = byId('controls'), result = byId('editor-message');
    const intro = byId('intro-text');
    const sectionTitle = byId('section-title');
    const sectionText = byId('section-text');
    const visibilityForm = byId('visibility-form');
    const visibilityInputs = [...visibilityForm.querySelectorAll('input')];
    const file = byId('view-file');
    const drafts = new Set();
    let sending = false;
    let committed;
    for (const id of ['intro-form', 'section-form', 'visibility-form']) {
        byId(id).addEventListener('input', () => drafts.add(id));
    }
    async function applySetting(payload) {
        if (sending || controls.inert) return false;
        sending = true;
        result.dataset.kind = 'waiting';
        result.textContent = 'Применяем…';
        try {
            await link.send('command', payload);
            result.dataset.kind = 'success';
            result.textContent = {
                save_version: 'Версия сохранена', delete_version: 'Версия удалена',
                load_version: 'Версия открыта', import_view: 'Настройки импортированы',
            }[payload.operation] || 'Изменения применены';
            return true;
        } catch (error) {
            result.dataset.kind = 'error';
            result.textContent = error.message;
            return false;
        } finally {
            sending = false;
        }
    }
    function renderVersions(versions) {
        const list = byId('versions');
        const signature = JSON.stringify(versions);
        if (list.dataset.rows === signature) return;
        list.dataset.rows = signature;
        list.replaceChildren(...versions.map(version => {
            const row = document.createElement('li');
            const name = document.createElement('strong');
            const buttons = document.createElement('div');
            buttons.className = 'compact-actions';
            name.textContent = version.name;
            for (const [operation, label] of [['load_version', 'Открыть'], ['delete_version', 'Удалить']]) {
                const button = document.createElement('button');
                button.type = 'button';
                button.dataset.operation = operation;
                button.dataset.argument = version.id;
                button.textContent = label;
                button.setAttribute('aria-label', label + ' — ' + version.name);
                buttons.append(button);
            }
            row.append(name, buttons);
            return row;
        }));
    }

    function syncForms() {
        if (!drafts.has('intro-form')) intro.value = committed.intro;
        if (!drafts.has('section-form')) {
            sectionTitle.value = committed.section ? committed.sectionTitle : '';
            sectionText.value = committed.section ? committed.sectionText : '';
        }
        if (!drafts.has('visibility-form')) {
            for (const input of visibilityInputs) input.checked = !committed.hiddenSections.includes(input.name);
        }
    }

    controls.addEventListener('click', event => {
        const button = event.target.closest('button');
        if (!button) return;
        if (button.dataset.tab) {
            for (const tab of controls.querySelectorAll('[data-tab]')) tab.setAttribute('aria-pressed', String(tab === button));
            for (const panel of controls.querySelectorAll('[data-panel]')) panel.hidden = panel.dataset.panel !== button.dataset.tab;
        } else if (button.dataset.operation) {
            applySetting({operation:button.dataset.operation, argument:button.dataset.argument});
        }
    });
    function setupForm(id, operation, value) {
        byId(id).addEventListener('submit', async event => {
            event.preventDefault();
            const argument = value();
            if (await applySetting({operation, argument}) && JSON.stringify(value()) === JSON.stringify(argument)) {
                drafts.delete(id);
                if (committed) syncForms();
            }
        });
    }
    setupForm('intro-form', 'edit_intro', () => intro.value);
    setupForm('section-form', 'edit_section', () => ({title:sectionTitle.value, text:sectionText.value}));
    setupForm('visibility-form', 'visibility', () => visibilityInputs.filter(input => !input.checked).map(input => input.name));

    byId('export-view').addEventListener('click', () => {
        if (!committed) return;
        const preset = {format:'behind-the-web', version:1, view:committed};
        const url = URL.createObjectURL(new Blob([JSON.stringify(preset, null, 2)], {type:'application/json'}));
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = 'behind-the-web.json';
        anchor.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        result.dataset.kind = 'success';
        result.textContent = 'Файл настроек подготовлен';
    });
    byId('import-view').addEventListener('click', () => file.click());
    file.addEventListener('change', async () => {
        const selected = file.files[0];
        file.value = '';
        if (!selected) return;
        try {
            if (selected.size > 8192) throw new Error('Файл настроек должен быть меньше 8 КБ');
            let preset;
            try { preset = JSON.parse(await selected.text()); }
            catch { throw new Error('Не удалось прочитать файл JSON'); }
            await applySetting({operation:'import_view', argument:preset});
        } catch (error) {
            result.dataset.kind = 'error';
            result.textContent = error.message;
        }
    });
    byId('version-form').addEventListener('submit', async event => {
        event.preventDefault();
        const name = byId('version-name');
        const argument = name.value;
        if (await applySetting({operation:'save_version', argument}) && name.value === argument) name.value = '';
    });
    return {
        render(state, allowed) {
            controls.inert = !allowed;
            if (!allowed) {
                committed = undefined;
                drafts.clear();
            }
            committed = state.view;
            syncForms();
            for (const [operation, key] of [['photo','photo'], ['decor','decor'], ['section','section'], ['layout','projectsFirst']]) {
                controls.querySelector(`[data-operation="${operation}"]`).setAttribute('aria-pressed', String(committed[key]));
            }
            byId('undo').disabled = !state.undo;
            byId('redo').disabled = !state.redo;
            for (const type of ['theme', 'accent']) {
                for (const button of controls.querySelectorAll(`[data-operation="${type}"]`)) {
                    button.setAttribute('aria-pressed', String(button.dataset.argument === state.view[type]));
                }
            }
            renderVersions(state.versions);
        },
    };
}
