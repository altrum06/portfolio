import { byId, setupControls, transport } from './controls.mjs';

const main = byId('magic-content');
const frame = byId('preview');
const link = transport(false, main.dataset.csrf);
const controls = setupControls(link);
const connection = byId('connection');
const banner = byId('preview-status');
const compare = byId('compare');
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
const themes = new Map([...document.querySelectorAll('[data-operation="theme"]')]
    .map(button => [button.dataset.argument, button.textContent.trim()]));
const original = {theme:'original', accent:'standard', projectsFirst:false, photo:false, section:false, decor:false, intro:'', hiddenSections:[]};

let state, documentCopy, originalIntro, appearance, qrTimer;
let comparing = false;

function movePreviewTo(node) {
    if (!node || node.hidden) return;
    const windowCopy = node.ownerDocument.defaultView;
    const bounds = node.getBoundingClientRect();
    windowCopy.scrollTo({top:Math.max(0, windowCopy.scrollY + bounds.top - 16), behavior:reduced ? 'instant' : 'smooth'});
}

function setAppearance(view) {
    if (!documentCopy || JSON.stringify(view) === appearance) return;
    const doc = documentCopy;
    const body = doc.body;
    body.dataset.layout = view.theme;
    body.dataset.accent = view.accent;
    doc.querySelector('.hero-section').classList.toggle('photo-left', view.photo);
    body.classList.toggle('frame-detail', view.decor);

    const intro = doc.querySelector('.hero-description');
    if (view.intro) intro.textContent = view.intro;
    else intro.replaceChildren(...originalIntro.map(node => node.cloneNode(true)));

    const projects = doc.getElementById('projects');
    if ((projects.previousElementSibling?.id === 'home') !== view.projectsFirst) {
        if (view.projectsFirst) doc.getElementById('home').after(projects);
        else doc.getElementById('contacts').before(projects);
    }
    for (const key of ['education', 'skills', 'projects']) {
        const hidden = view.hiddenSections.includes(key);
        doc.getElementById(key).hidden = hidden;
        for (const anchor of doc.querySelectorAll(`a[href="#${key}"]`)) anchor.hidden = hidden;
    }
    doc.querySelector('.biography-grid').classList.toggle('without-education', view.hiddenSections.includes('education'));

    let addition = doc.getElementById('workshop-section');
    if (view.section && !addition) {
        addition = doc.createElement('section');
        addition.id = 'workshop-section';
        addition.className = 'container workshop-addition';
        addition.append(doc.createElement('h2'), doc.createElement('p'));
    }
    if (view.section) {
        addition.querySelector('h2').textContent = view.sectionTitle;
        addition.querySelector('p').textContent = view.sectionText;
        if (projects.nextElementSibling !== addition) projects.after(addition);
    } else addition?.remove();

    for (const button of document.querySelectorAll('[data-jump]')) {
        const section = doc.getElementById(button.dataset.jump);
        button.hidden = !section || section.hidden;
    }
    appearance = JSON.stringify(view);
    byId('preview-layout').textContent = 'Копия портфолио · ' + themes.get(view.theme);
}

function syncPreview() {
    if (!state || !documentCopy) return;
    compare.disabled = false;
    compare.setAttribute('aria-pressed', String(comparing));
    compare.textContent = comparing ? 'Вернуться к версии' : 'Сравнить с оригиналом';
    setAppearance(comparing ? original : state.view);
    const status = comparing ? 'Оригинал для сравнения' : 'Готово';
    if (banner.textContent !== status) banner.textContent = status;
}

function attachDocument() {
    const loaded = frame.contentDocument;
    if (!loaded?.getElementById('hero-title')) {
        banner.textContent = 'Предпросмотр недоступен. Обнови страницу';
        documentCopy = null;
        return;
    }
    if (loaded === documentCopy) return;
    documentCopy = loaded;
    originalIntro = [...loaded.querySelector('.hero-description').childNodes].map(node => node.cloneNode(true));
    appearance = null;
    syncPreview();
}

frame.addEventListener('load', attachDocument);
if (frame.contentDocument?.getElementById('hero-title')) attachDocument();
byId('controls').inert = true;
link.connect(next => {
    if (state?.epoch === next.epoch && next.rev <= state.rev) {
        byId('controls').inert = false;
        return;
    }
    if (comparing && JSON.stringify(state?.view) !== JSON.stringify(next.view)) comparing = false;
    state = next;
    controls.render(state, true);
    byId('pair-approve').hidden = next.phone !== 'pending';
    byId('pair-disconnect').hidden = next.phone === 'none';
    if (next.phone !== 'none') {
        byId('pair-message').textContent = {pending:'Запрос с телефона. Подтверди подключение.', connected:'Телефон подключён', reconnecting:'Телефон ждёт переподключения'}[next.phone];
        byId('pair-qr').hidden = true;
        byId('pair-link').hidden = true;
        clearTimeout(qrTimer);
    }
    syncPreview();
}, message => {
    connection.textContent = message;
    if (message !== 'На связи') byId('controls').inert = true;
});

byId('phone-open').addEventListener('click',()=>byId('phone-dialog').showModal());
byId('pair-new').addEventListener('click',async()=>{
    try {
        const pair=await link.send('pair',{});
        const qr=byId('pair-qr'), anchor=byId('pair-link');
        qr.src=pair.qr+'?t='+Date.now(); qr.hidden=false;
        anchor.href=pair.url;anchor.hidden=false;
        byId('pair-message').textContent='Код действует 2 минуты';
        clearTimeout(qrTimer);
        qrTimer=setTimeout(()=>{
            qr.hidden=true;anchor.hidden=true;byId('pair-message').textContent='Срок действия кода истёк';
        },pair.valid_for*1000);
    } catch(error){byId('pair-message').textContent=error.message;}
});
for(const action of ['approve','disconnect']) byId('pair-'+action).addEventListener('click',async()=>{
    try {await link.send('phone/access',{action});if(action==='disconnect')byId('pair-message').textContent='Телефон отключён';}
    catch(error){byId('pair-message').textContent=error.message;}
});

byId('preview-size').addEventListener('change', event => {
    frame.dataset.size = event.target.value;
});
for (const button of document.querySelectorAll('[data-jump]')) {
    button.addEventListener('click', () => movePreviewTo(documentCopy?.getElementById(button.dataset.jump)));
}
compare.addEventListener('click', () => {
    if (!state || !documentCopy) return;
    comparing = !comparing;
    syncPreview();
});
window.addEventListener('pagehide', event => {
    if (event.persisted) return;
    clearTimeout(qrTimer);
    link.close();
});
