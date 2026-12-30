/* Papers: receipts, bills and statements. Taking them in at the top of the
   Inbox, the paper beside its entry, one paper by itself, the Documents page
   that finds any of them again, and the folder they may be saved to.
   Reading them, and what comes of it, is the server's
   (app/edition/documents.py). */

/* The top of the Inbox: drop, choose, paste or photograph. */
const EditionDrop = {
    TYPES: '.pdf,.jpg,.jpeg,.png,.webp,.ofx,.qfx,.qbo,application/pdf,image/jpeg,image/png,image/webp',
    MOST: 25 * 1024 * 1024,  // the server's own limit, said before a long upload
    AT_ONCE: 3,
    EVERY: 2000,  // how often the reading is asked about, in milliseconds
    _queue: [],
    _sending: 0,
    _all: 0,      // files of this round, and how many of them have been sent
    _sent: 0,
    _said: [],    // what became of a file that is not simply taken: {name, text, ref, hash}
    _banks: [],   // a bank's own files, to be asked about once the rest is sent: [file, what the server found in it]
    _papers: { left: 0, most: 0, ended: 0, reading: false, paused: false },
    _timer: null,

    html(data) {
        if (App.isLocked()) return '';
        EditionDrop._papers.ended = 0;  // said once, not at each visit
        EditionDrop._count(data);
        EditionDrop._afterSignIn();
        setTimeout(EditionDrop._leftInFolder, 0);  // once the page is there
        return `<section class="ed-drop" id="ed-drop" data-write aria-labelledby="ed-drop-h">
            <div class="ed-drop__row"><h3 id="ed-drop-h">Drop receipts, bills or statements here</h3>
                <button type="button" class="btn btn-primary" onclick="$('#ed-files').click()">Choose files</button>
                <button type="button" class="btn btn-secondary ed-drop__photo" onclick="$('#ed-photo').click()">Take a photo</button></div>
            <input type="file" id="ed-files" multiple accept="${EditionDrop.TYPES}" aria-label="Receipts, bills or statements" hidden onchange="EditionDrop.chosen(this)">
            <input type="file" id="ed-photo" accept="image/*" capture="environment" aria-label="A photo of a receipt or bill" hidden onchange="EditionDrop.chosen(this)">
            <p class="ed-meta">PDF, JPEG or PNG, or your bank's OFX, QFX or QBO file. ${EditionDrop._whereHtml()}</p>
            <div id="ed-drop-now">${EditionDrop._nowHtml()}</div>
            <div id="ed-drop-left"></div>
            <span id="ed-drop-heard" class="visually-hidden" role="status"></span>
        </section>`;
    },

    // Where pages are read. A server's page may be open on a phone, so "this
    // computer" would be wrong there. "Nobody" is said only when it is known.
    _whereHtml() {
        const s = EditionAIState.now;
        const where = s && s.pages ? EditionAIState.where() : '';
        const say = ['PraxeumBooks reads the pages itself.'];
        if (where) say.push('One it cannot read goes to your AI.', EditionAIState.labelHtml(where));
        if (s && s.assistant) say.push(`${escapeHtml(s.assistant)} can look at receipts and bills here${s.assistant === 'Claude Code' ? ', and what it looks at goes to Anthropic.' : ', and what it looks at goes to the company that makes it.'}`);
        if (s && !where && !s.assistant) say.push('They are not sent to anyone.');
        return say.join(' ');
    },

    _count(data) {
        const p = EditionDrop._papers;
        const open = (data.documents || []).filter(d => d.state === 'waiting' || d.state === 'reading');
        p.left = open.length;
        p.reading = open.some(d => d.state === 'reading');
        p.paused = !!data.paused;
        // read to the last one: how many they were is said until more come
        p.ended = p.left ? 0 : p.most || p.ended;
        p.most = p.left ? Math.max(p.most, p.left) : 0;
        EditionDrop._watch();
    },

    _nowHtml() {
        const { _queue, _sending, _all, _sent, _said, _papers: p } = EditionDrop;
        const papers = n => `${n} ${n === 1 ? 'paper' : 'papers'}`;
        let line = '';
        let bar = '';
        if (_queue.length || _sending) {
            line = `Taking in ${Math.min(_sent + 1, _all)} of ${_all}. Keep this window open.`;
            bar = [_sent, _all];
        } else if (p.left && p.reading) {
            line = `Reading ${p.most - p.left + 1} of ${p.most}. You can go on working.`;
            bar = [p.most - p.left, p.most];
        } else if (p.left) {
            line = `${papers(p.left)} ${p.left === 1 ? 'waits' : 'wait'} to be read.${p.paused ? ' Automation is paused.' : ''}`;
        } else if (p.ended) {
            line = p.ended === 1 ? 'The paper is read. Look below at what it needs.' : `All ${p.ended} papers are read. Look below at what each one needs.`;
        }
        return `${line ? `<p class="ed-drop__line"><span id="ed-drop-line">${line}</span>${bar ? ` <progress aria-labelledby="ed-drop-line" value="${bar[0]}" max="${bar[1]}"></progress>` : ''}</p>` : ''}
            ${_said.length ? `<ul class="ed-drop__said">${_said.map(s => `<li><strong>${escapeHtml(s.name)}</strong>: ${escapeHtml(s.text)}${s.hash
                ? ` <a href="${escapeHtml(s.hash)}">Open the bank page</a>` : s.ref
                ? ` <a href="#/documents/${escapeHtml(s.ref)}" onclick="return App.openOver(event, this.getAttribute('href'))">Look at it</a>` : ''}</li>`).join('')}</ul>
                <button type="button" class="btn btn-sm btn-secondary" onclick="EditionDrop.clear()">OK</button>` : ''}`;
    },

    // Files in the watched folder that could not be taken in: nobody looks for
    // them in Settings.
    async _leftInFolder() {
        const r = await API.revalidate('/edition/folder').catch(() => ({}));
        const box = $('#ed-drop-left');
        const left = box && r.status === 200 && r.body && r.body.on ? r.body.problems || [] : [];
        if (!left.length) return;
        box.innerHTML = `<p class="ed-drop__line">${left.length === 1 ? 'One file in your folder was' : `${left.length} files in your folder were`} not taken in.</p>
            <ul class="ed-drop__said">${left.map(p => `<li>${p.name ? `<strong>${escapeHtml(p.name)}</strong>: ` : ''}${escapeHtml(p.why)}</li>`).join('')}</ul>`;
    },

    // The line changes every second or two: a screen reader hears where it
    // starts and where it ends.
    _draw(heard) {
        const box = $('#ed-drop-now');
        if (!box) return;
        const html = EditionDrop._nowHtml();
        if (box.dataset.was !== html) { box.innerHTML = html; box.dataset.was = html; }
        if (heard) $('#ed-drop-heard').textContent = heard;
    },

    // Signing in draws the whole page anew: what was not taken in is kept for it.
    _afterSignIn() {
        try {
            const kept = JSON.parse(sessionStorage.getItem('ed_drop_signed_out') || 'null');
            sessionStorage.removeItem('ed_drop_signed_out');
            if (kept && kept.name && kept.text) EditionDrop._said.push(kept);
        } catch (e) { /* it is not said again */ }
    },

    clear() {
        EditionDrop._said = [];
        EditionDrop._draw();
        $('#ed-drop button').focus({ preventScroll: true });
    },

    // -------------------------------------------------- taking files in

    chosen(input) {
        EditionDrop.take([...input.files]);
        input.value = '';  // the same file can be chosen again
    },

    take(files) {
        if (!files.length) return;
        if (!EditionDrop._queue.length && !EditionDrop._sending) { EditionDrop._all = 0; EditionDrop._sent = 0; EditionDrop._said = []; }
        EditionDrop._all += files.length;
        EditionDrop._queue.push(...files);
        EditionDrop._draw(`Taking in ${files.length === 1 ? 'one file' : `${files.length} files`}.`);
        while (EditionDrop._sending < EditionDrop.AT_ONCE && EditionDrop._queue.length) EditionDrop._next();
    },

    // One request for each file, a few at a time: 200 photos in one request
    // would show nothing until the end, and lose all of them to one fault.
    async _next() {
        EditionDrop._sending += 1;
        while (EditionDrop._queue.length) {
            await EditionDrop._send(EditionDrop._queue.shift());
            EditionDrop._sent += 1;
            EditionDrop._draw();
        }
        EditionDrop._sending -= 1;
        if (EditionDrop._sending) return;
        await EditionDrop._askBanks();
        await EditionDrop._look();
        const heard = $('#ed-drop-line');
        const taken = EditionDrop._said.filter(s => s.taken).map(s => `${s.name}: ${s.text}`);
        const not = EditionDrop._said.length - taken.length;
        EditionDrop._draw([heard ? heard.textContent : '', ...taken, not ? `${not} not taken as usual, see the list.` : ''].filter(Boolean).join(' ').trim());
    },

    async _send(file) {
        const say = (text, ref) => EditionDrop._said.push({ name: file.name, text, ref });
        if (file.size > EditionDrop.MOST) { say('This file is larger than 25 MB. Save it smaller, or in parts.'); return; }
        const form = new FormData();
        form.append('file', file, file.name);
        let r;
        try {
            r = await fetch('/api/edition/documents', { method: 'POST', credentials: 'same-origin', body: form });
        } catch (err) {
            // the program is gone: the rest would fail one by one
            const rest = EditionDrop._queue.splice(0).length;
            EditionDrop._sent += rest;
            say(`PraxeumBooks stopped answering.${rest ? ` ${rest} more ${rest === 1 ? 'file was' : 'files were'} not taken in.` : ''} Start it again and drop the files again. None is taken twice.`);
            return;
        }
        if (r.status === 401 && window.PraxeumBooksAuth) {
            const rest = EditionDrop._queue.splice(0).length;
            EditionDrop._sent += rest;
            // of the few sent together only the first says it
            if (EditionDrop._said.some(s => s.signIn)) return;
            const said = { name: file.name, signIn: true, text: 'This file was not taken in, and those after it neither: your sign-in had ended. Sign in again, then drop the files again. None is taken twice.' };
            EditionDrop._said.push(said);
            try { sessionStorage.setItem('ed_drop_signed_out', JSON.stringify({ name: said.name, text: said.text })); } catch (e) { /* only said here then */ }
            window.PraxeumBooksAuth.promptAuth();
            return;
        }
        if (!r.ok) { say(await API.responseError(r, 'This file was not taken in')); return; }
        const took = await r.json().catch(() => null) || {};
        if (took.bank_file) { EditionDrop._banks.push([file, took.bank_file]); return; }
        if (!took.again) EditionDrop._papers.most += 1;  // some may be read before the first look
        if (took.again || took.said) say(took.said || 'You already gave PraxeumBooks this one.', took.ref);
    },

    // Transactions from the bank, and no paper: they go where Banking,
    // "Import file" puts them, by the same import, which leaves out what is
    // there already.
    async _askBanks() {
        for (const [file, bank] of EditionDrop._banks.splice(0)) {
            const say = (text, hash, taken = false) => EditionDrop._said.push({ name: file.name, text, hash, taken });
            const lines = n => `${n} ${n === 1 ? 'line' : 'lines'}`;
            const where = `${bank.name}, ending ${bank.last4}`;
            if (!await askConfirm(`${file.name} is a file from your bank with ${lines(bank.lines)} of ${where}. Put them on the bank page of that account? Lines it has already are left out, and nothing is entered in your books by this.`)) {
                say('Nothing was taken from this file.');
                continue;
            }
            const form = new FormData();
            form.append('file', file, file.name);
            const r = await API.fetch(`/api/bank-import/import/${Number(bank.id)}`, { method: 'POST', body: form }).catch(() => null);
            if (!r || !r.ok) { say(r ? await API.responseError(r, 'This file was not taken in') : 'PraxeumBooks stopped answering, so it is not known whether this file was taken in. Drop it again: no line is taken twice.'); continue; }
            const took = await r.json().catch(() => ({}));
            const { imported = 0, skipped = 0, matched = 0 } = took;
            say(`${lines(imported)} went to the bank page of ${where}.${skipped ? ` ${skipped} ${skipped === 1 ? 'was' : 'were'} there already.` : ''}${matched ? ` ${matched} ${matched === 1 ? 'belongs to an entry' : 'belong to entries'} in your books.` : ''}`, `#/banking/${Number(bank.account_id)}`, true);
        }
    },

    // ------------------------------------------- following the reading

    // Only while something is being read and the Inbox is what is shown.
    _watch() {
        clearTimeout(EditionDrop._timer);
        if (EditionDrop._papers.left) EditionDrop._timer = setTimeout(EditionDrop._look, EditionDrop.EVERY);
    },

    async _look() {
        if (!$('#ed-drop')) return;
        if (document.hidden) { EditionDrop._watch(); return; }
        const r = await API.revalidate('/edition/inbox?group=open');
        if (r.status !== 200 || !r.body) { EditionDrop._watch(); return; }
        const had = EditionDrop._papers.left;
        EditionDrop._count(r.body);
        EditionDrop._draw(had && !EditionDrop._papers.left ? 'All papers are read.' : '');
        EditionInbox.arrived(r.body);
    },

    // -------------------------------------- the whole page takes a drop

    _here() {
        const box = $('#ed-drop');
        return box && box.offsetParent ? box : null;
    },

    over(e) {
        const box = EditionDrop._here();
        if (!box || !e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) return;
        // without this the window would open the file and leave the app
        e.preventDefault();
        const may = !App.dialogOpen();
        e.dataTransfer.dropEffect = may ? 'copy' : 'none';
        box.classList.toggle('ed-drop--over', may);
    },

    away(e) {
        if (e && e.relatedTarget) return;  // only from one part of the page to another
        const box = $('#ed-drop');
        if (box) box.classList.remove('ed-drop--over');
    },

    drop(e) {
        const box = EditionDrop._here();
        if (!box || !e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) return;
        e.preventDefault();
        EditionDrop.away();
        if (App.dialogOpen()) return;
        const folders = [...(e.dataTransfer.items || [])].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(x => x && x.isDirectory).map(x => x.name);
        EditionDrop.take([...e.dataTransfer.files].filter(f => !folders.includes(f.name)));
        for (const name of folders) EditionDrop._said.push({ name, text: 'This is a folder. Open it, choose the files in it and drop those.' });
        EditionDrop._draw();
    },

    // A picture copied from a mail or a screenshot. Text goes with cells
    // copied from a sheet, and those are not a paper.
    paste(e) {
        const files = [...((e.clipboardData && e.clipboardData.files) || [])];
        if (!files.length || !EditionDrop._here() || App.dialogOpen() || e.clipboardData.getData('text/plain')) return;
        e.preventDefault();
        EditionDrop.take(files.map(f => (f.name === 'image.png' ? new File([f], 'Pasted picture.png', { type: f.type }) : f)));
    },
};

/* The paper itself: its pages, larger or smaller, turned, and the place of a
   field marked on it. One is shown at a time. */
const EditionPaper = {
    SIZES: [1, 1.5, 2, 3],
    _doc: null,
    _n: 1,
    _size: 0,
    _turn: 0,
    _mark: null,

    load(ref) { return API.get(`/edition/documents/${encodeURIComponent(ref)}`); },

    html(doc) {
        Object.assign(EditionPaper, { _doc: doc, _n: 1, _size: 0, _turn: 0, _mark: null });
        const total = (doc.page_list || []).length;
        const none = doc.code === 'password' ? 'The page shows here once the file is open.' : 'PraxeumBooks cannot show this file. Try "Open the file".';
        // words, not signs: the app hides a button that starts with "+" from who may only look
        const act = (label, call, text = label) => `<button type="button" class="btn btn-sm btn-secondary" ${text === label ? '' : `aria-label="${label}" title="${label}" `}onclick="EditionPaper.${call}">${text}</button>`;
        return `<section class="ed-paper" aria-label="The paper">
            <div class="ed-paper__bar">
                <button type="button" class="btn btn-sm btn-secondary ed-paper__fold" aria-expanded="true" aria-controls="ed-paper-view" onclick="EditionPaper.fold(this)">Hide the paper</button>
                ${total > 1 ? `${act('Page before', 'go(-1)', '&#8249;')}<span id="ed-paper-n" role="status"></span>${act('Next page', 'go(1)', '&#8250;')}` : ''}
                ${total ? act('Smaller', 'size(-1)') + act('Larger', 'size(1)') + act('Turn', 'turn()') : ''}
                ${EditionPaper._splits(doc) ? `<button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionPaper.split(this)">${total > 1 ? 'Each page is its own paper' : 'These are two papers'}</button>` : ''}
                <a href="/api/edition/documents/${encodeURIComponent(doc.ref)}/file" target="_blank" title="${escapeHtml(doc.name)}">Open the file</a></div>
            <div id="ed-paper-view" class="ed-paper__view${total ? '' : ' ed-paper__view--none'}"${total ? ' tabindex="0" role="group"' : ''}>
                ${total ? EditionPaper._sheet()
                    : `<p class="ed-note">${none}</p>`}</div>
        </section>`;
    },

    // Several receipts in one file, and PraxeumBooks could not take them
    // apart by itself: one card would enter one of them, and the rest be lost.
    _splits(doc) {
        const total = (doc.page_list || []).length;
        return !App.isLocked() && ['in_inbox', 'needs_you'].includes(doc.shown) && doc.kind !== 'statement' && (total > 1 || (total === 1 && doc.several));
    },

    async split(button) {
        const doc = EditionPaper._doc;
        const total = doc.page_list.length;
        const say = total > 1 ? `Make ${total} papers of this file, one of each page? Each gets a card of its own.` : 'Cut this picture in two? Each part gets a card of its own.';
        if (!await askConfirm(`${say} This card is put away, and the file stays under Documents.`)) return;
        await Edition.working(button, async () => {
            await API.post(`/edition/documents/${encodeURIComponent(doc.ref)}/split`, {});
            toast('PraxeumBooks reads each of them now.');
            closeModal();
            if (location.hash.startsWith('#/documents')) await App.navigate(location.hash);
            else await App.navigate('#/inbox');
        });
    },

    _sheet() { return '<div class="ed-paper__sheet"><div class="ed-paper__page"><img alt="" draggable="false" onerror="EditionPaper.broken()"><span class="ed-paper__mark" hidden></span></div></div>'; },

    _src() { return `/api/edition/documents/${encodeURIComponent(EditionPaper._doc.ref)}/pages/${EditionPaper._n}?width=1400`; },

    _page() { return (EditionPaper._doc.page_list || [])[EditionPaper._n - 1]; },

    // Everything in shares of the page, so nothing is measured again when
    // the window changes its size.
    draw() {
        const view = $('#ed-paper-view');
        const page = EditionPaper._doc && EditionPaper._page();
        const sheet = view && view.querySelector('.ed-paper__sheet');
        if (!page || !sheet) return;
        const { _doc: doc, _n: n, _turn: turn } = EditionPaper;
        const total = doc.page_list.length;
        const w = Number(page.width) || 612;
        const h = Number(page.height) || 792;
        const side = turn % 2 === 1;
        sheet.style.width = `${EditionPaper.SIZES[EditionPaper._size] * 100}%`;
        sheet.style.aspectRatio = side ? `${h} / ${w}` : `${w} / ${h}`;
        const face = sheet.firstElementChild;
        face.style.width = side ? `${(w / h) * 100}%` : '100%';
        face.style.height = side ? `${(h / w) * 100}%` : '100%';
        face.style.transform = `translate(-50%, -50%) rotate(${turn * 90}deg)`;
        const img = face.querySelector('img');
        const src = EditionPaper._src();
        if (img.getAttribute('src') !== src) img.src = src;
        const name = `${total > 1 ? `Page ${n} of ${total}` : 'The page'} of ${doc.name}`;
        img.alt = name;
        view.setAttribute('aria-label', name);
        const at = $('#ed-paper-n');
        if (at) at.textContent = `Page ${n} of ${total}`;
        const m = EditionPaper._mark;
        const mark = face.querySelector('.ed-paper__mark');
        mark.hidden = !m || m.page !== n;
        if (!mark.hidden) {
            const [x0, y0, x1, y1] = m.box;
            Object.assign(mark.style, { left: `${(x0 / w) * 100}%`, top: `${(y0 / h) * 100}%`, width: `${((x1 - x0) / w) * 100}%`, height: `${((y1 - y0) / h) * 100}%` });
        }
    },

    // An img only says that it failed. Asked again, the server says why: a
    // locked PDF's password is forgotten when the app closes.
    async broken() {
        const doc = EditionPaper._doc;
        const r = await fetch(EditionPaper._src(), { credentials: 'same-origin' }).catch(() => null);
        const why = r && !r.ok ? await API.responseError(r, 'This page cannot be shown') : 'This page cannot be shown.';
        const view = $('#ed-paper-view');
        if (!view || EditionPaper._doc !== doc) return;
        const tried = view.dataset.tried;
        delete view.dataset.tried;
        if (!r || r.status !== 423 || App.isLocked()) { view.innerHTML = `<p class="ed-note">${escapeHtml(why)} Try "Open the file".</p>`; return; }
        view.innerHTML = `<div class="ed-note" data-write><p>${tried ? 'That password does not open this PDF.' : 'This PDF is locked. PraxeumBooks forgets its password when it is closed.'}</p>
            <div class="form-group ed-part"><label for="ed-paper-password">Password of this file</label>
                <input type="password" id="ed-paper-password" data-write autocomplete="off" onkeydown="if (event.key === 'Enter') { event.preventDefault(); $('#ed-paper-open').click(); }"></div>
            <button type="button" id="ed-paper-open" class="btn btn-secondary ed-part" data-write onclick="EditionPaper.unlock(this)">Show the page</button></div>`;
        if (tried) $('#ed-paper-password').focus();
    },

    async unlock(button) {
        const word = $('#ed-paper-password').value;
        if (!word) { $('#ed-paper-password').focus(); return; }
        await Edition.working(button, async () => {
            await API.post(`/edition/documents/${encodeURIComponent(EditionPaper._doc.ref)}/password`, { password: word });
            const view = $('#ed-paper-view');
            view.dataset.tried = '1';  // the server only keeps it: whether it was right, the page says
            view.innerHTML = EditionPaper._sheet();
            EditionPaper.draw();
        });
    },

    go(by) {
        const n = EditionPaper._n + by;
        if (n < 1 || n > EditionPaper._doc.page_list.length) return;
        EditionPaper._n = n;
        EditionPaper.draw();
        $('#ed-paper-view').scrollTop = 0;
    },

    size(by) {
        EditionPaper._size = Math.min(Math.max(EditionPaper._size + by, 0), EditionPaper.SIZES.length - 1);
        EditionPaper.draw();
        EditionPaper._see();
    },

    turn() { EditionPaper._turn = (EditionPaper._turn + 1) % 4; EditionPaper.draw(); },

    // the narrow window's: there the paper lies above the entry
    fold(button) {
        const view = $('#ed-paper-view');
        view.hidden = !view.hidden;
        button.setAttribute('aria-expanded', String(!view.hidden));
        button.textContent = view.hidden ? 'Show the paper' : 'Hide the paper';
    },

    // The dialog can be made narrower than the window (dialog_frame.js, which
    // says so as a resize): the paper then lies above the entry as well.
    fit() {
        const box = $('.ed-beside');
        if (box) box.classList.toggle('ed-beside--one', box.clientWidth > 0 && box.clientWidth < 620);
    },

    // from the entry up to the paper, where one lies above the other
    show() {
        if ($('#ed-paper-view').hidden) EditionPaper.fold($('.ed-paper__fold'));
        $('.ed-paper').scrollIntoView({ block: 'start' });
        EditionPaper._see();
        focusFor($('#ed-paper-view'), _byKeyboard());
    },

    // `place`: {page, box}, or null when it is not on the paper
    mark(place) {
        EditionPaper._mark = place && Array.isArray(place.box) ? place : null;
        if (EditionPaper._mark) EditionPaper._n = place.page;
        EditionPaper.draw();
        EditionPaper._see();
    },

    // Only the paper's own box is scrolled: the entry stays where it is.
    _see() {
        const view = $('#ed-paper-view');
        const mark = view && view.querySelector('.ed-paper__mark:not([hidden])');
        if (!mark) return;
        const m = mark.getBoundingClientRect();
        const v = view.getBoundingClientRect();
        if (m.top < v.top || m.bottom > v.bottom) view.scrollTop += m.top - v.top - v.height / 3;
        if (m.left < v.left || m.right > v.right) view.scrollLeft += m.left - v.left - v.width / 3;
    },

    // ----------------------------- a field of the entry, on the paper

    // by the last word of the field's key (cards.py)
    NAMES: { date: 'date', due_date: 'due', bill_number: 'number', ref_number: 'number', reference: 'number', payee: 'vendor', name: 'vendor', vendor_id: 'vendor' },

    // What the paper says for this field, or null. An amount is found by
    // what it is: one line's amount may be the total, or the tax. The one a
    // check found wrong is shown beside the total.
    said(doc, field, wrong = false) {
        const found = (doc && doc.facts) || {};
        if (field.type === 'money') {
            const units = EditionInbox._units;
            const equal = ['total', 'subtotal', 'tax', 'tip'].map(k => found[k]).find(f => f && f.value !== null && f.value !== undefined && units(f.value) === units(field.value));
            return equal || (wrong && found.total) || ((doc && doc.marks) || {})[field.key] || null;
        }
        // else the place the server knows for it, without its words
        return found[EditionPaper.NAMES[String(field.key).split('.').pop()]] || ((doc && doc.marks) || {})[field.key] || null;
    },
};

window.addEventListener('resize', EditionPaper.fit);

/* One paper by itself, and the page that finds any of them. */
const EditionDocuments = {
    STATES: {
        entered: ['Entered', 'badge-paid'],
        on_bank_page: ['On your bank page', 'badge-pending'],
        in_inbox: ['In the Inbox', 'badge-pending'],
        needs_you: ['Needs you', 'badge-pending'],
        waiting: ['Waits to be read', 'badge-draft'],
        reading: ['Being read', 'badge-draft'],
        aside: ['Nothing to enter', 'badge-draft'],
        undone: ['Undone', 'badge-draft'],
        not_entered: ['Not entered', 'badge-draft'],
    },
    KINDS: { receipt: 'Receipt', bill: 'Bill', credit: 'Vendor credit', refund: 'Money back', statement: 'Statement', other: 'Other paper' },
    _query: '',
    _open: null,

    title(d) {
        if (!d.vendor) return d.name;
        return `${d.vendor}${d.amount ? `, ${formatCurrency(d.amount)}` : ''}`;
    },

    // why a paper has no entry yet
    why(d) {
        if (d.why) return d.why;
        if (d.shown === 'undone') return 'Its entry was undone.';
        if (d.shown === 'not_entered') return 'You said "Not this" to its entry.';
        return d.state === 'stuck' ? 'PraxeumBooks could not read this one.' : 'PraxeumBooks cannot tell what this is. Look at it and choose.';
    },

    // Why the person's own assistant cannot help with this one. `not_shown`
    // is the server's: a page whose numbers it cannot cover.
    notShownHtml(d, more = '') {
        const s = EditionAIState.now;
        if (!d.not_shown || !s || !s.assistant) return '';
        return `<div class="${more}ed-meta">${escapeHtml(s.assistant)} may not look at this one: PraxeumBooks found no words it can read on the page, so it cannot cover bank and tax numbers there.${App.isAdmin()
            ? ' <a href="#/settings" onclick="EditionAIState.toSettings()">Allow such pages in Settings</a>' : ''}</div>`;
    },

    // in the Inbox's "Needs you": it wants a person, and has no entry
    needs(d) { return d.shown === 'needs_you'; },

    cardHtml(d) {
        const name = escapeHtml(d.name);
        const open = `href="#/documents/${escapeHtml(d.ref)}" onclick="return App.openOver(event, this.getAttribute('href'))"`;
        return `<li class="ed-card ed-card--look" data-ref="${escapeHtml(d.ref)}">
            <div class="ed-card__what"><a class="ed-title" ${open}>${name}</a>
                <div class="ed-why">${escapeHtml(EditionDocuments.why(d))}</div>
                ${EditionDocuments.notShownHtml(d)}
                <div class="ed-meta">Taken in ${EditionInbox._when(d.received_at)}. Nothing is entered from it yet.</div></div>
            <div class="ed-card__do"><a class="btn btn-primary" aria-label="Look at ${name}" ${open}>Look</a></div>
        </li>`;
    },

    // --------------------------------------------- one paper's dialog

    async view(ref) {
        const d = await EditionPaper.load(ref);
        EditionDocuments._open = d;
        openModal(EditionDocuments.title(d), `<div class="ed-beside">${EditionPaper.html(d)}
            <form id="ed-doc" class="ed-item" data-ref="${escapeHtml(d.ref)}" data-enter-submits onsubmit="EditionDocuments.submit(event)">${EditionDocuments._html(d)}</form></div>`, { wide: true });
        EditionPaper.draw();
    },

    _html(d) {
        const facts = Object.entries({ vendor: 'From', date: 'Date', due: 'Due', number: 'Number', subtotal: 'Before tax', tax: 'Tax', tip: 'Tip', total: 'Total' })
            .filter(([k]) => d.facts && d.facts[k] && d.facts[k].printed)
            .map(([k, label]) => `<dt>${label}</dt><dd>${escapeHtml(d.facts[k].printed)}${d.facts[k].box ? ` <button type="button" class="btn btn-sm btn-secondary" data-readonly-ok aria-label="Show on the paper: ${label}" onclick="EditionPaper.mark(EditionDocuments._open.facts.${k})">Show</button>` : ''}</dd>`).join('');
        const from = { folder: 'your folder', assistant: 'an assistant' }[d.origin];
        const act = (label, call, more = 'data-write') => `<button type="button" class="btn btn-secondary" ${more} onclick="EditionDocuments.${call}">${label}</button>`;
        const free = ['needs_you', 'aside', 'undone', 'not_entered'].includes(d.shown);
        const main = d.shown === 'needs_you';
        // also after a "Not this": the app may have taken it for something else
        const which = (main || d.shown === 'not_entered') && d.code !== 'password';
        return `${EditionDocuments._stateHtml(d)}${free ? EditionDocuments.notShownHtml(d, 'ed-part ') : ''}
            ${facts ? `<section class="ed-part"><h3>What PraxeumBooks read</h3><dl class="ed-facts">${facts}</dl></section>` : ''}
            ${free && d.code === 'password' ? `<div class="form-group ed-part" data-write><label for="ed-doc-password">Password of this file</label>
                <input type="password" id="ed-doc-password" autocomplete="off" aria-describedby="ed-doc-password-help">
                <span id="ed-doc-password-help" class="ed-meta">PraxeumBooks remembers it only until it is closed. The words of the paper are kept with your books.</span></div>` : ''}
            ${which ? `<fieldset class="ed-modes" data-write><legend>What is it?</legend>${Object.entries(EditionDocuments.KINDS).filter(([k]) => k !== 'other').map(([k, label]) =>
                `<label class="ed-mode"><input type="radio" name="ed-doc-kind" value="${k}" required${d.kind === k ? ' checked' : ''}> ${label}</label>`).join('')}
                <span class="ed-meta">You fill in what is missing on the next screen. Nothing is entered until you say yes there.</span></fieldset>` : ''}
            <p class="ed-part ed-meta">${escapeHtml(d.name)}. Taken in ${EditionInbox._when(d.received_at)}${from ? ` from ${from}` : ''}${d.received_by && !from ? ` by ${escapeHtml(d.received_by)}` : ''}.${d.how === 'ai' ? ' An AI read it.' : ''}</p>
            <p id="ed-error" class="ed-error" role="alert"></p>
            <div class="form-actions ed-actions"><button type="button" class="btn btn-secondary" onclick="closeModal()">Close</button>
                ${free && !d.entry ? act('Delete', 'remove(this)', 'data-destructive data-admin') : ''}
                ${free && d.shown !== 'aside' ? act('Nothing to enter', 'aside(this)') : ''}
                ${free && d.code !== 'password' ? act(main ? 'Read it again' : 'Prepare it again', 'again(this)') : ''}
                ${main || which ? `<button type="submit" class="btn btn-primary" data-write>${d.code === 'password' ? 'Open it' : 'Enter it myself'}</button>` : ''}</div>`;
    },

    _stateHtml(d) {
        const say = (kind, html) => `<p class="note--${kind} ed-note">${html}</p>`;
        // a link may lead to another page only: never what a paper says
        const link = d.entry && /^#\//.test(d.entry.hash || '') ? ` <a href="${escapeHtml(d.entry.hash)}">Open the entry</a>` : '';
        const item = d.item ? ` <a href="#/inbox/${escapeHtml(d.item.ref)}">Look at its lines</a>` : '';
        if (d.shown === 'entered') return say('ok', `It is in your books.${link}${d.kind === 'statement' ? item : ''}`);
        if (d.shown === 'on_bank_page') return say('caution', `${EditionDocuments._linesText(d)}${item} <a href="#/banking">Open the bank page</a>`);
        if (d.shown === 'in_inbox') return say('caution', `It waits in your Inbox for your yes.${d.item ? ` <a href="#/inbox/${escapeHtml(d.item.ref)}">Look at the entry</a>` : ''}`);
        if (d.shown === 'reading') return say('plain', 'PraxeumBooks is reading it now.');
        if (d.shown === 'waiting') return say('plain', 'It waits to be read.');
        if (d.shown === 'aside' && d.code === 'apart') return say('plain', escapeHtml(d.why));
        if (d.shown === 'aside') return say('plain', 'Kept here. Nothing was entered from it.');
        if (d.shown !== 'needs_you') return say('plain', escapeHtml(EditionDocuments.why(d)) + link);
        return say('caution', escapeHtml(EditionDocuments.why(d)));
    },

    // A statement on the bank page is in the books line by line, not as a whole.
    _linesText({ lines }) {
        if (!lines) return 'It is on your bank page. Not every line has a category yet.';
        const n = Number(lines.waiting);
        return `On your bank page: ${Number(lines.entered)} ${Number(lines.entered) === 1 ? 'line' : 'lines'} entered, ${n} ${n === 1 ? 'waits' : 'wait'} for a category.`;
    },

    submit(e) {
        e.preventDefault();
        const d = EditionDocuments._open;
        const button = e.target.querySelector('[type="submit"]');
        const word = $('#ed-doc-password');
        if (word) {
            if (!word.value) { word.focus(); return null; }
            return EditionDocuments._do(button, 'password', { password: word.value }, 'PraxeumBooks tries to open it now.', 'read');
        }
        const kind = $('[name="ed-doc-kind"]:checked');
        return EditionDocuments._do(button, 'enter', { kind: kind.value }, '', 'fill');
    },

    again(button) { return EditionDocuments._do(button, 'again', null, 'PraxeumBooks reads it now.', 'read'); },

    aside(button) { return EditionDocuments._do(button, 'aside', null, `${EditionDocuments._open.name} is kept under Documents. Nothing was entered.`); },

    async remove(button) {
        const d = EditionDocuments._open;
        if (!await askConfirm(`Delete ${d.name} for good? It cannot be brought back.`, { danger: true })) return;
        await Edition.working(button, async () => {
            await API.del(`/edition/documents/${encodeURIComponent(d.ref)}`);
            toast(`Deleted: ${d.name}`);
            await EditionDocuments._after(d.ref);
        });
    },

    async _do(button, what, body, said, then) {
        const { ref } = EditionDocuments._open;
        $('#ed-error').textContent = '';
        await Edition.working(button, async () => {
            let r;
            try {
                r = await API.post(`/edition/documents/${encodeURIComponent(ref)}/${what}`, body || {});
            } catch (err) { $('#ed-error').textContent = err.message; return; }
            if (then === 'fill') {
                if (r.shown === 'in_inbox' && r.item) { await App.navigate(`#/inbox/${r.item.ref}`); return; }
                $('#ed-error').textContent = EditionDocuments.why(r);
                return;
            }
            if (said) toast(said);
            await EditionDocuments._after(ref);
        });
    },

    // The dialog closes and what lies under it is drawn again.
    async _after(ref) {
        closeModal();
        if ($('#ed-open')) await EditionInbox._again(ref);
        else await App.navigate(location.hash);
    },

    // ------------------------------------------------ the page itself

    FIELDS: ['q', 'vendor', 'year', 'low', 'high', 'state'],

    async render(query) {
        const asked = Object.fromEntries(EditionDocuments.FIELDS.filter(k => query && query[k]).map(k => [k, query[k]]));
        EditionDocuments._query = new URLSearchParams(asked).toString();
        EditionInbox._order = [];  // an entry opened from here is not one of a row
        const data = await API.get(`/edition/documents?${EditionDocuments._query}`);
        const now = new Date().getFullYear();
        const years = Array.from({ length: 8 }, (_, n) => now - n);  // as long as tax papers are kept
        const { files = 0, bytes = 0 } = data.kept || {};
        const year = y => `<option value="${y}"${String(y) === String(asked.year || '') ? ' selected' : ''}>${y}</option>`;
        const box = (key, label, more) => `<div class="form-group"><label for="ed-find-${key}">${label}</label><input id="ed-find-${key}" name="${key}" value="${escapeHtml(asked[key] || '')}" autocomplete="off" data-readonly-ok ${more}></div>`;
        const states = [['', 'All papers'], ['needs_you', 'Need you'], ['aside', 'Nothing to enter']];
        return `<div class="page-header page-header--filters"><h2>Documents</h2></div>
            <p class="ed-lead">Every receipt, bill and statement you gave PraxeumBooks stays here with the entry made from it.${files ? ` ${files} ${files === 1 ? 'paper' : 'papers'}, ${formatFileSize(bytes)} in your company file.` : ''}</p>
            <form id="ed-find" class="ed-find" data-readonly-ok onsubmit="EditionDocuments.find(event)">
                ${box('q', 'Words on the paper', 'type="search" placeholder="toner, 10482, Shell"')}
                ${box('vendor', 'Vendor', 'type="text"')}
                <div class="form-group"><label for="ed-find-year">Year</label><select id="ed-find-year" name="year" data-no-search data-readonly-ok><option value="">Any</option>${years.map(year).join('')}</select></div>
                ${box('low', 'Amount from', 'type="text" inputmode="decimal" size="10"')}
                ${box('high', 'Amount to', 'type="text" inputmode="decimal" size="10"')}
                <div class="form-group"><label for="ed-find-state">Show</label><select id="ed-find-state" name="state" data-no-search data-readonly-ok>${states.map(([v, label]) => `<option value="${v}"${v === (asked.state || '') ? ' selected' : ''}>${label}</option>`).join('')}</select></div>
                <div class="ed-find__do"><button type="submit" class="btn btn-primary" data-readonly-ok>Find</button>
                    ${EditionDocuments._query ? '<a class="btn btn-secondary" href="#/documents">Show all</a>' : ''}</div>
            </form>
            ${data.documents.length ? `<ul class="ed-cards" id="ed-found">${data.documents.map(EditionDocuments._rowHtml).join('')}</ul>${EditionDocuments._moreHtml(data.next)}`
                : `<div class="empty-state"><p>${EditionDocuments._query ? 'Nothing was found. Try fewer words, or another year.' : 'No papers yet. Drop receipts, bills or statements at the top of your <a href="#/inbox">Inbox</a>.'}</p></div>`}
            ${files && !App.isLocked() ? `<section class="ed-export" aria-labelledby="ed-export-h"><h3 id="ed-export-h">Take a year with you</h3>
                <p class="ed-lead">One zip file with every paper of that year in a folder for each vendor, and a list you can open in Excel. For your accountant, or to keep.</p>
                <div class="ed-ai-row"><label for="ed-export-year">Year</label><select id="ed-export-year" data-no-search data-readonly-ok onchange="EditionDocuments.exportYear(this.value)">${years.map(y => `<option>${y}</option>`).join('')}</select>
                    <a id="ed-export" class="btn btn-secondary" target="_blank" hidden></a><span id="ed-export-none" role="status"></span></div></section>` : ''}`;
    },

    mount() { if ($('#ed-export-year')) EditionDocuments.exportYear($('#ed-export-year').value); },

    _rowHtml(d) {
        const [word, badge] = EditionDocuments.STATES[d.shown] || EditionDocuments.STATES.needs_you;
        const kind = EditionDocuments.KINDS[d.kind];
        const name = d.vendor ? `${escapeHtml(d.name)}. ` : '';
        // the search and the year's zip file count it so (documents.py)
        const undated = d.date || ['waiting', 'reading'].includes(d.shown) ? '' : `No date was read, so it counts as ${String(d.received_at).slice(0, 4)}. `;
        return `<li class="ed-card" data-ref="${escapeHtml(d.ref)}"><div class="ed-card__what">
            <a class="ed-title" href="#/documents/${escapeHtml(d.ref)}" onclick="return App.openOver(event, this.getAttribute('href'))">${escapeHtml(EditionDocuments.title(d))}</a> <span class="badge ${badge}">${word}</span>
            <div class="ed-meta">${kind && d.kind !== 'other' ? `${kind}${d.date ? `, ${d.kind === 'statement' ? 'up to' : 'dated'} ${formatDate(d.date)}` : ''}. ` : ''}${name}${d.shown === 'on_bank_page' && d.lines ? `${EditionDocuments._linesText(d)} ` : ''}${undated}Taken in ${EditionInbox._when(d.received_at)}.</div></div></li>`;
    },

    _moreHtml(next) {
        return next ? `<p class="ed-more" id="ed-more"><button type="button" class="btn btn-secondary" data-readonly-ok onclick="EditionDocuments.more(this, ${Number(next)})">Show older ones</button></p>` : '';
    },

    async more(button, before) {
        await Edition.working(button, async () => {
            const data = await API.get(`/edition/documents?before=${before}&${EditionDocuments._query}`);
            const list = $('#ed-found');
            const had = list.children.length;
            list.insertAdjacentHTML('beforeend', data.documents.map(EditionDocuments._rowHtml).join(''));
            $('#ed-more').outerHTML = EditionDocuments._moreHtml(data.next) || '<p id="ed-more"></p>';
            const first = list.children[had];
            if (first) focusFor(first.querySelector('a'), _byKeyboard());
        });
    },

    find(e) {
        e.preventDefault();
        const asked = new URLSearchParams();
        for (const k of EditionDocuments.FIELDS) {
            let value = e.target.elements[k].value.trim();
            if (value && (k === 'low' || k === 'high')) {
                value = value.replace(/[$,\s]/g, '');
                if (!(Number(value) >= 0)) { toast('Write the amount as a number, such as 42.50.', 'error'); e.target.elements[k].focus(); return null; }
            }
            if (value) asked.set(k, value);
        }
        return App.navigate(`#/documents${asked.toString() ? `?${asked}` : ''}`);
    },

    // A year without papers has nothing to save, and the link would open a refusal.
    async exportYear(value) {
        const year = Number(value);
        const found = await API.get(`/edition/documents?year=${year}`).then(r => r.documents.length, () => 0);
        const link = $('#ed-export');
        if (!link || Number($('#ed-export-year').value) !== year) return;
        link.hidden = !found;
        link.href = `/api/edition/documents/export?year=${year}`;
        link.textContent = `Save ${year}`;
        $('#ed-export-none').textContent = found ? '' : `There are no papers of ${year}.`;
    },
};

/* Settings, Connections: a folder whose new files are taken in by themselves.
   On the program's own computer only. */
const EditionFolder = {
    section() {
        return `<div class="settings-section" data-group="connections" id="settings-edition-folder" hidden role="group" aria-labelledby="settings-h-edition-folder">
            <div class="settings-h-row"><h3 id="settings-h-edition-folder">Folder for papers</h3>${hintList('Folder for papers', [
                { id: 'ed-folder-help', text: `Save receipts, bills and statements into one folder, from a scanner, a mail or a phone that shares it.
                PraxeumBooks takes them in while it is open, and they appear in your <a href="#/inbox">Inbox</a>.
                It never deletes a file: one it has taken is moved into the folder <strong>Done</strong> inside it.
                Use the folder on one computer only.` }])}</div>
            <div id="ed-folder"></div></div>`;
    },

    async load() {
        const section = $('#settings-edition-folder');
        if (!section) return;
        const r = await API.revalidate('/edition/folder');
        const now = r.status === 200 && r.body && r.body.available ? r.body : null;
        SettingsPage._showSection(section, !!now);
        if (now) EditionFolder._draw(now);
    },

    _draw(f) {
        const cloud = Number(f.only_in_cloud) || 0;
        $('#ed-folder').innerHTML = `<p class="ed-note ${f.on ? 'note--ok' : 'note--plain'}" role="status">${f.on
            ? `PraxeumBooks takes in what is saved in <strong>${escapeHtml(f.folder || 'the folder an administrator chose')}</strong>` : 'Off. No folder is looked at.'}</p>
            ${(f.problems || []).length ? `<ul class="ed-note note--caution ed-folder__problems">${f.problems.map(p => `<li>${p.name ? `<strong>${escapeHtml(p.name)}</strong>: ` : ''}${escapeHtml(p.why)}</li>`).join('')}</ul>` : ''}
            ${cloud ? `<p class="ed-note note--caution">${cloud} ${cloud === 1 ? 'file is' : 'files are'} only in the cloud. In File Explorer, right-click the folder and choose "Always keep on this device".</p>` : ''}
            ${App.isAdmin() ? `<div class="ed-ai-row"><label for="ed-folder-path">Folder</label>
                <input type="text" id="ed-folder-path" autocomplete="off" spellcheck="false" value="${escapeHtml(f.folder || f.offered || '')}" aria-describedby="ed-folder-path-help" onkeydown="EditionAIPage.enter(event, 'ed-folder-use')">
                <button type="button" id="ed-folder-use" class="btn ${f.on ? 'btn-secondary' : 'btn-primary'}" onclick="EditionFolder.use(this)">${f.on ? 'Use this one instead' : 'Use this folder'}</button>
                ${f.on ? '<button type="button" class="btn btn-secondary" onclick="EditionFolder.stop(this)">Stop</button>' : ''}</div>
            <p id="ed-folder-path-help" class="ed-meta">${f.on ? 'Files it has taken in are in its folder Done.' : 'It is made if it is not there yet.'}</p>` : ''}`;
    },

    async _save(button, change, said) {
        await Edition.working(button, async () => {
            EditionFolder._draw(await API.put('/edition/folder', change, { readOnly: true }));
            toast(said);
            focusFor($('#ed-folder-use'), _byKeyboard());
        });
    },

    use(button) {
        const path = $('#ed-folder-path').value.trim();
        if (!path) { toast('Write the folder first.', 'error'); $('#ed-folder-path').focus(); return null; }
        return EditionFolder._save(button, { on: true, folder: path }, 'Saved. What you save there comes to your Inbox.');
    },

    stop(button) { return EditionFolder._save(button, { on: false }, 'Stopped. The files stay where they are.'); },
};

Edition.install('taking papers in', () => {
    document.addEventListener('dragover', EditionDrop.over);
    document.addEventListener('dragleave', EditionDrop.away);
    document.addEventListener('drop', EditionDrop.drop);
    document.addEventListener('paste', EditionDrop.paste);
    document.addEventListener('visibilitychange', () => { if (!document.hidden && EditionDrop._papers.left) EditionDrop._look(); });
});

Edition.install('Documents', () => {
    App.routes['/documents'] = { page: 'documents', label: 'Documents', render: (_id, query) => EditionDocuments.render(query), mount: () => EditionDocuments.mount() };
    App.routes['/documents/:id'] = { page: 'documents', label: 'Document', document: true,
        render: (ref) => App.withDocument(() => EditionDocuments.render(), () => EditionDocuments.view(ref)), mount: () => EditionDocuments.mount() };
    FastRack.CATALOG.splice(2, 0, { id: 'edition_documents', label: 'Documents', kind: 'nav', target: '#/documents', page: 'documents', write: true });
    // under the Inbox, and shown when it is (EditionInbox._offer)
    $('#sidebar .nav-link[data-page="inbox"]').closest('li').insertAdjacentHTML('afterend', `<li data-write data-hidden-kind="1" hidden>
        <a href="#/documents" class="nav-link" data-page="documents"><span class="nav-icon" aria-hidden="true">&#9636;</span>
        Documents</a></li>`);
});

Edition.install('Settings, the folder for papers', () => {
    Edition.afterRender(SettingsPage, root => {
        const t = document.createElement('template');
        t.innerHTML = EditionFolder.section();
        root.querySelector('#settings-edition-ai').after(t.content);
    });
    const connections = SettingsPage.loadSwitchboard;
    SettingsPage.loadSwitchboard = () => Promise.all([connections(), EditionFolder.load()]);
});

/* Settings, Backups: papers make a company file larger than upstream's 1 GB,
   and the server takes such a backup (documents.BACKUP_MOST, the same number). */
Edition.install('Settings, larger backups', () => {
    const theirs = SettingsPage.restoreFromFile;
    SettingsPage.RESTORE_FILE_MAX = 20 * 1024 ** 3;
    SettingsPage.restoreFromFile = function (input) {
        const file = input && input.files && input.files[0];
        if (!file || file.size <= SettingsPage.RESTORE_FILE_MAX) return theirs.call(this, input);
        input.value = '';
        toast('This file is larger than 20 GB, more than any company backup. Nothing was changed.', 'error');
        return undefined;
    };
});
