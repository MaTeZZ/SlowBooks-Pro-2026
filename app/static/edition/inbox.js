/* The Inbox: what the assistant, a schedule or a paper prepared, and the
   person's yes to it. Two groups, Ready and Needs you; one dialog per item,
   which holds every decision. Nothing here posts by itself: each yes is a request the
   server checks again (app/edition/routes.py). */

const EditionInbox = {
    _tag: null,
    _busy: false,
    _limits: { batch_most: 25, batch_total: '0' },
    // what the person took the tick from, or gave it to, kept while the list
    // is drawn again
    _left: new Set(),
    _taken: new Set(),
    _item: null,
    _order: [],     // {ref, wish, document} of the items, as the list shows them
    _known: new Map(),  // ref -> the item as the last list had it; gone: true once it is on none
    _seen: '',      // what the list on the page was drawn from
    _stale: false,  // decided in the dialog, and the list under it not drawn again yet
    _last: null,    // the yes before this one, said in the dialog of the next
    _paper: null,   // the paper beside the open item
    _shownAt: 0,
    _wentOn: 0,     // when the next one took the place of the one before it
    // Name -> function(value) -> HTML: how a part of the server's `more`
    // (routes.MORE) is drawn under the list. Each part adds its own.
    MORE: { due: v => EditionSchedules.dueHtml(v), went_out: v => EditionSchedules.wentOutHtml(v) },
    TOO_SOON: 700,  // nobody has looked at a paper in less, in milliseconds

    STATES: {
        applied: ['Done', 'badge-paid'],
        rejected: ['Not this', 'badge-draft'],
        undone: ['Undone', 'badge-draft'],
    },
    // a void and a sent email cannot be taken back
    FOR_GOOD: ['void', 'invoice_email', 'invoice_mark_sent'],
    // Where a step's record is seen: [its table, its address, its name].
    // By the address the step was sent to.
    RECORDS: {
        expenses: ['transactions', '#/expenses', () => 'expense'],
        bills: ['bills', '#/bills', () => 'bill'],
        invoices: ['invoices', '#/invoices', () => T('invoice')],
        recurring: ['invoices', '#/invoices', () => T('invoice')],
        journal: ['transactions', '#/journal', () => 'journal entry'],
        banking: ['transactions', '#/journal', () => 'bank entry'],
        payments: ['payments', '#/payments', () => Terms.text('payment')],
        'bill-payments': ['bill_payments', '#/bill-payments', () => 'bill payment'],
        vendors: ['vendors', '#/vendors', () => 'vendor'],
        customers: ['customers', '#/customers', () => T('customer')],
        'vendor-credits': ['vendor_credits', '#/vendor-credits', () => 'vendor credit'],
    },

    // ------------------------------------------------------------ the page

    async render(query) {
        const done = !!query && query.show === 'done';
        const [data] = await Promise.all([
            API.get(done ? `/edition/inbox?group=done${query.before ? `&before=${Number(query.before)}` : ''}` : '/edition/inbox?group=open'),
            EditionAsk.load(),
        ]);
        EditionInbox._limits = data;
        EditionInbox._stale = false;
        if (!done) EditionInbox._keep(data);  // the answers above the list say what became of their cards
        const tab = (href, label, on) => `<a href="${href}"${on ? ' aria-current="page"' : ''}>${label}</a>`;
        return `<div class="page-header page-header--filters">
                <h2>Inbox</h2>
                <div class="btn-group ed-tools">
                    <label class="ed-switch" data-write><input type="checkbox" role="switch" id="ed-pause"${data.paused ? ' checked' : ''} onchange="EditionInbox.pause(this)"> Pause all automation</label>
                    <button type="button" class="btn btn-secondary" data-write data-admin onclick="EditionInbox.showLimits()">Limits</button>
                </div>
            </div>
            ${done ? '' : EditionDrop.html(data) + EditionAsk.html()}
            <nav class="ed-tabs" aria-label="Inbox">${tab('#/inbox', 'Waiting', !done)}${tab('#/inbox?show=done', 'Done', done)}</nav>
            ${App.isLocked() ? '<p class="hint hint--locked ed-note">You can look at the Inbox. An administrator or a bookkeeper decides what is in it.</p>' : ''}
            <p id="ed-paused" class="note--caution ed-note" role="status"${data.paused ? '' : ' hidden'}>Automation is paused: no recurring ${T('invoice')} and no payment reminder is prepared or sent by itself, and no assistant can add anything. What is here already can still be decided.</p>
            ${done ? EditionInbox._doneHtml(data) : EditionInbox._openHtml(data)}`;
    },

    _openHtml(data) {
        const { items } = data;
        // papers with no entry yet: the ones being read are in the line above
        const papers = (data.documents || []).filter(EditionDocuments.needs);
        const ready = items.filter(i => i.state === 'ready');
        const look = items.filter(i => i.state !== 'ready');
        EditionInbox._keep(data);
        const due = data.reminders || [];
        const more = data.more || {};
        // counted as the menu counts them, drawn or not
        const n = Object.values(more).reduce((sum, part) => sum + (Number(part.n) || 0), 0);
        const page = html => `<div id="ed-open" data-waiting="${items.filter(i => i.state !== 'applying').length + papers.length + due.length + n}">
            <p id="ed-news" class="ed-note note--plain" role="status" hidden></p>${html}${EditionTax.remindersHtml(due)}${EditionInbox._moreHtml(more)}</div>`;
        if (!items.length && !papers.length) {
            return page(due.length || n ? '' : `<div class="empty-state"><p>Nothing is waiting for you.</p>
                <p>What you drop here, what <a href="#/settings" onclick="EditionInbox.toAssistant()">Claude Code</a> prepares, and the <a href="#/memorized">recurring ${T('invoices')}</a> you want to be asked about, wait here until you say yes.</p></div>`);
        }
        const picked = EditionInbox._firstPick(ready);
        const alone = ready.some(i => EditionInbox._onItsOwn(i));
        return page(`${ready.length ? `<section class="ed-group" aria-labelledby="ed-h-ready">
                <h3 id="ed-h-ready">Ready (${ready.length})</h3>
                <p class="ed-lead">Every check passed. Nothing is in your books until you say yes.${alone ? ' What an AI prepared without a paper is not ticked for you: look at it first.' : ''}</p>
                <div class="ed-batch" data-write>
                    <label><input type="checkbox" id="ed-all" onchange="EditionInbox.pickAll(this.checked)"> All</label>
                    <span id="ed-sum" role="status"></span>
                    <button type="button" id="ed-yes" class="btn btn-primary" onclick="EditionInbox.yesToAll()">Yes to all</button>
                </div>
                <ul class="ed-cards">${ready.map(i => EditionInbox._cardHtml(i, picked.has(i.ref))).join('')}</ul></section>` : ''}
            ${look.length || papers.length ? `<section class="ed-group" aria-labelledby="ed-h-look">
                <h3 id="ed-h-look">Needs you (${look.length + papers.length})</h3>
                <p class="ed-lead">Look at these one at a time. Each says why. Nothing is in your books until you say yes.</p>
                <ul class="ed-cards">${look.map(i => EditionInbox._cardHtml(i)).join('')}${papers.map(EditionDocuments.cardHtml).join('')}</ul></section>` : ''}`);
    },

    // One that cannot be drawn does not take the Inbox with it.
    _moreHtml(more) {
        const last = ['went_out'];  // what is only to be read comes after what waits
        return Object.entries(EditionInbox.MORE).sort(([a], [b]) => last.includes(a) - last.includes(b)).map(([name, draw]) => {
            if (!more[name]) return '';
            try { return draw(more[name]); } catch (err) { console.error(`PraxeumBooks could not show ${name} in the Inbox`, err); return ''; }
        }).join('');
    },

    // What the page and the dialogs know of the list, drawn or not.
    _keep(data) {
        EditionInbox._seen = EditionInbox._mark(data);
        const here = data.items.filter(i => i.state !== 'applying');
        EditionInbox._order = [...here.filter(i => i.state === 'ready'), ...here.filter(i => i.state !== 'ready')];
        for (const i of EditionInbox._known.values()) i.gone = true;
        for (const i of data.items) EditionInbox._known.set(i.ref, { state: i.state, reason: i.reason, gone: false });
    },

    _mark(data) {
        return [...data.items.map(i => `${i.ref} ${i.content_hash} ${i.state}`), ...(data.documents || []).filter(EditionDocuments.needs).map(d => `${d.ref} ${d.why || ''}`)].join();
    },

    // The list as it is now, in its place: the rest of the page, what is
    // typed in the question box and the scroll stay.
    _drawList(data) {
        EditionInbox._limits = data;
        EditionInbox._stale = false;
        $('#ed-open').outerHTML = EditionInbox._openHtml(data);
        EditionInbox._sum();
        EditionAsk.follow();
    },

    // The assistant has just prepared something: it belongs on the list at
    // once, unless somebody is at the list or in a dialog over it.
    async prepared() {
        EditionInbox.count();
        if (!$('#ed-open')) return;
        let data;
        try { data = await API.get('/edition/inbox?group=open'); } catch (err) { return; }  // the number still says it
        const list = $('#ed-open');
        if (!list) return;
        if (EditionInbox._busy || App.dialogOpen() || list.contains(document.activeElement)) EditionInbox.arrived(data);
        else EditionInbox._drawList(data);
    },

    // While papers are read, the list follows: drawn when nobody is at it,
    // so no button moves from under the pointer, and said when somebody is.
    arrived(data) {
        const list = $('#ed-open');
        if (!list || EditionInbox._busy || EditionInbox._mark(data) === EditionInbox._seen) return;
        if (App.dialogOpen() || (list.matches(':hover') && $('.ed-card', list)) || list.contains(document.activeElement)) {
            if (App.dialogOpen()) EditionInbox._stale = true;
            EditionInbox._news(-1);
            return;
        }
        EditionInbox._drawList(data);
    },

    _cardHtml(i, picked) {
        const title = escapeHtml(i.title);
        const ready = i.state === 'ready';
        return `<li class="ed-card${ready ? '' : ' ed-card--look'}" data-ref="${escapeHtml(i.ref)}" data-kind="${escapeHtml(i.kind)}" data-hash="${escapeHtml(i.content_hash)}" data-amount="${escapeHtml(i.amount || '0')}">
            ${ready ? `<input type="checkbox" class="ed-pick" data-write aria-label="Choose ${title}"${picked ? ' checked' : ''} onchange="EditionInbox.pick(this)">` : ''}
            <div class="ed-card__what">
                ${EditionInbox._link(i)}
                ${ready ? '' : `<div class="ed-why">${escapeHtml(EditionInbox._why(i))}</div>`}
                ${EditionDocuments.notShownHtml(i)}
                ${i.origin === 'schedule' && i.note && !(i.reason || '').startsWith(i.note) ? `<div class="ed-why">${escapeHtml(i.note)}</div>` : ''}
                ${i.lines && i.lines.length ? `<div>${i.lines.map(escapeHtml).join(' &middot; ')}</div>` : ''}
                <div class="ed-meta">${i.date ? `Dated ${formatDate(i.date)}. ` : ''}${EditionInbox._from(i)}</div>
            </div>
            <div class="ed-card__do">${ready ? `<button type="button" class="btn btn-primary" data-write aria-label="Yes to ${title}" onclick="EditionInbox.yes(this)">Yes</button>` : ''}
                <a class="btn ${ready ? 'btn-secondary' : 'btn-primary'}" href="#/inbox/${escapeHtml(i.ref)}" aria-label="Look at ${title}" onclick="return App.openOver(event, this.getAttribute('href'))">Look</a></div>
        </li>`;
    },

    _link(i) {
        return `<a class="ed-title" href="#/inbox/${escapeHtml(i.ref)}" onclick="return App.openOver(event, this.getAttribute('href'))">${escapeHtml(EditionInbox._title(i))}</a>`;
    },

    // A decided statement has nothing "to enter" any more: what came of its
    // lines stands under the title.
    _title(i) {
        return i.kind === 'statement' && EditionInbox.STATES[i.state] ? i.title.replace(/(: \d+ lines?), \d+ to enter.*$/, '$1') : i.title;
    },

    _from(i, whole = false) {
        if (i.origin === 'document') return `Read from your paper, ${EditionInbox._when(i.made_at)}.`;
        if (i.origin === 'bank') return `Made from a line of your bank, ${EditionInbox._when(i.made_at)}.`;
        if (i.asked_for) {
            const words = (i.asked_for.words || []).map(w => `"${escapeHtml(whole || w.length <= 120 ? w : `${w.slice(0, 120).trimEnd()}…`)}"`);
            return `Asked for by ${escapeHtml(i.asked_for.by || 'you')}: ${words.join(', then ')}, ${EditionInbox._when(i.made_at)}.`;
        }
        const who = i.origin === 'schedule' ? `your recurring ${T('invoices')}` : escapeHtml(i.proposer || 'an assistant');
        return `Prepared by ${who}, ${EditionInbox._when(i.made_at)}.`;
    },

    // PraxeumBooks takes a schedule's card back when its invoice is made or skipped elsewhere
    _by(i) { return `Decided by ${i.decided_by || 'PraxeumBooks'}, ${EditionInbox._when(i.decided_at)}.`; },

    _why(i) {
        if (i.reason) return i.reason;
        return i.state === 'applying' ? 'This is being entered right now.' : 'Look at this before you decide.';
    },

    _when(iso) {
        return iso ? new Date(iso).toLocaleString('en-US', { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' }) : '';
    },

    _doneHtml(data) {
        if (!data.items.length) return '<div class="empty-state"><p>Nothing has been decided yet.</p></div>';
        return `<ul class="ed-cards">${data.items.map(i => {
            const [word, badge] = EditionInbox.STATES[i.state];
            const undo = i.state === 'applied' && !EditionInbox.FOR_GOOD.includes(i.kind);
            return `<li class="ed-card" data-ref="${escapeHtml(i.ref)}">
                <div class="ed-card__what">
                    ${EditionInbox._link(i)} <span class="badge ${badge}">${word}</span>
                    ${i.reason ? `<div class="ed-why">${escapeHtml(i.reason)}</div>` : ''}
                    <div class="ed-meta">${i.date ? `Dated ${formatDate(i.date)}. ` : ''}${escapeHtml(EditionInbox._by(i))}</div>
                </div>
                <div class="ed-card__do">${undo ? `<button type="button" class="btn btn-secondary" data-write aria-label="Undo ${escapeHtml(i.title)}" onclick="EditionInbox.undo([this.closest('[data-ref]').dataset.ref])">Undo</button>` : ''}</div>
            </li>`;
        }).join('')}</ul>
        ${data.next ? `<p class="ed-more"><a class="btn btn-secondary" href="#/inbox?show=done&amp;before=${Number(data.next)}">Show older ones</a></p>` : ''}`;
    },

    mount() {
        EditionInbox._sum();
        EditionAsk._grow();
    },

    toAssistant() {
        try { sessionStorage.setItem('settings_focus', 'settings-claude-code'); } catch (e) { /* it opens at its top */ }
    },

    async pause(box) {
        try {
            const now = await API.put('/edition/settings', { paused: box.checked }, { readOnly: true });
            box.checked = now.paused;
            $('#ed-paused').hidden = !now.paused;
            EditionInbox._limits.paused = now.paused;
            EditionAsk.redraw();
        } catch (err) {
            box.checked = !box.checked;
            toast(err.message, 'error');
        }
    },

    // ------------------------------------------- several with one yes

    // An amount in ten-thousandths, whole numbers only: the server compares
    // the total to the last cent.
    _units(amount) {
        const [whole, part = ''] = String(amount || '0').replace('-', '').split('.');
        return Number(whole + (part + '0000').slice(0, 4));
    },

    // An AI's own figures: from words typed here, which can be read in more
    // than one way, or prepared in its own window (Claude Code) from no paper.
    // No check can say that it is what the person meant, so a person looks.
    _onItsOwn(i) { return !!i.wish || (i.origin === 'ai' && !i.document); },

    // As many as one yes may take, bar the ones the tick was taken from, and
    // those a person has to tick.
    _firstPick(ready) {
        const { batch_most, batch_total } = EditionInbox._limits;
        const most = EditionInbox._units(batch_total);
        const picked = new Set();
        let sum = 0;
        for (const i of ready) {
            const more = sum + EditionInbox._units(i.amount);
            if (picked.size >= batch_most || more > most || EditionInbox._left.has(i.ref)) continue;
            if (EditionInbox._onItsOwn(i) && !EditionInbox._taken.has(i.ref)) continue;
            picked.add(i.ref);
            sum = more;
        }
        return picked;
    },

    _picks() { return $$('#ed-open .ed-pick').filter(b => b.checked).map(b => b.closest('[data-ref]')); },

    pick(box) {
        EditionInbox._ticked(box, box.checked);
        EditionInbox._sum();
    },

    _ticked(box, on) {
        const { ref } = box.closest('[data-ref]').dataset;
        EditionInbox._left[on ? 'delete' : 'add'](ref);
        EditionInbox._taken[on ? 'add' : 'delete'](ref);
    },

    pickAll(on) {
        for (const box of $$('#ed-open .ed-pick')) {
            box.checked = on;
            EditionInbox._ticked(box, on);
        }
        EditionInbox._sum();
    },

    _total(cards) {
        const sum = cards.reduce((n, c) => n + EditionInbox._units(c.dataset.amount), 0);
        return { sum, text: `${Math.floor(sum / 10000)}.${String(sum % 10000).padStart(4, '0')}` };
    },

    _sum() {
        const button = $('#ed-yes');
        if (!button) return;
        const { batch_most, batch_total } = EditionInbox._limits;
        const cards = EditionInbox._picks();
        const n = cards.length;
        const every = $$('#ed-open .ed-pick').length;
        const { sum, text } = EditionInbox._total(cards);
        const all = $('#ed-all');
        all.checked = n > 0 && n === every;
        all.indeterminate = n > 0 && n < every;
        const over = n > batch_most ? `One yes takes at most ${batch_most}. Untick some.`
            : sum > EditionInbox._units(batch_total) ? `One yes covers at most ${formatCurrency(batch_total)}. Untick some, or say yes to large ones one at a time.` : '';
        $('#ed-sum').textContent = n ? `${n} of ${every} chosen${sum ? `, ${formatCurrency(text)} in all` : ''}.${over ? ` ${over}` : ''}` : 'Tick the ones you want to say yes to.';
        $('#ed-sum').classList.toggle('ed-why', !!over);
        button.textContent = !n ? 'Yes to these' : n === 1 ? 'Yes to this one' : n === every ? `Yes to all ${n}` : `Yes to these ${n}`;
        button.disabled = !n || !!over;
    },

    async yesToAll() {
        const cards = EditionInbox._picks();
        const { sum, text: shown } = EditionInbox._total(cards);
        await EditionInbox._doing($('#ed-yes'), async () => {
            const items = cards.map(c => ({ ref: c.dataset.ref, content_hash: c.dataset.hash }));
            const said = await API.post('/edition/proposals/approve-batch', { items, shown_total: shown });
            const stuck = said.results.filter(r => r.state !== 'applied');
            if (stuck.length) toast(`${said.applied} of ${items.length} done. ${stuck[0].reason || ''}`, 'error');
            else EditionInbox._saidYes(`Done: ${said.applied} item${said.applied === 1 ? '' : 's'}${sum ? `, ${formatCurrency(shown)}` : ''}`, cards.map(c => c.dataset));
        }, true);
    },

    // --------------------------------------------------------- one yes

    async yes(button) {
        const { ref, hash } = button.closest('[data-ref]').dataset;
        await EditionInbox._doing(button, async () => {
            const said = await API.post(`/edition/proposals/${encodeURIComponent(ref)}/approve`, { content_hash: hash });
            if (said.state === 'applied') EditionInbox._saidYes(`Done: ${EditionInbox._title(said)}`, [said]);
            else toast(said.reason, 'error');
        }, true, ref);
    },

    // `done`: each item's ref and kind
    _saidYes(text, done) {
        const refs = done.filter(i => !EditionInbox.FOR_GOOD.includes(i.kind)).map(i => i.ref);
        if (!refs.length) toastPosted(text);
        else toastAction(text, 'Undo', () => EditionInbox.undo(refs), 10000, null, { posted: true });
    },

    // One decision at a time. The page is drawn again whatever came of it:
    // a refusal too can have changed the item.
    async _doing(button, work, redraw, ref) {
        if (EditionInbox._busy) return;
        EditionInbox._busy = true;
        const words = button ? button.textContent : '';
        if (button) { button.disabled = true; button.textContent = 'Working…'; }
        try {
            await work();
        } catch (err) {
            toast(err.message, 'error');
        } finally {
            EditionInbox._busy = false;
            if (button && button.isConnected) { button.disabled = false; button.textContent = words; }
        }
        if (redraw) await EditionInbox._again(ref);
    },

    // A date of Tax season stands among the items and is none: it has no ref.
    _refOf(link) { return link.closest('[data-ref]')?.dataset.ref; },

    // The list drawn again, the keyboard on the item that took this one's
    // place, or on the heading when there is none. Only while the Inbox is
    // what is in view: another page, or a form over this one, is not touched.
    async _again(ref) {
        if (!$('#page-content .ed-tabs') || App.dialogOpen()) return;
        const links = () => $$('#page-content .ed-title');
        const at = links().findIndex(a => EditionInbox._refOf(a) === ref);
        if ($('#ed-open')) {
            try {
                const data = await API.get('/edition/inbox?group=open');
                // another page, or a form, came in its place meanwhile
                if (!$('#ed-open') || App.dialogOpen()) return;
                EditionInbox._drawList(data);
            } catch (err) { toast(err.message, 'error'); return; }
        } else await App.navigate(location.hash);
        const now = links();
        const to = now.find(a => EditionInbox._refOf(a) === ref) || now[Math.min(Math.max(at, 0), now.length - 1)] || $('#page-content h2');
        if (!to) return;
        if (to.tagName === 'H2') to.setAttribute('tabindex', '-1');
        focusFor(to, _byKeyboard());
    },

    async undo(refs) {
        let asked = false;
        await EditionInbox._doing(null, async () => {
            const all = await Promise.all(refs.map(ref => API.get(`/edition/proposals/${encodeURIComponent(ref)}`)));
            const able = all.filter(i => i.can_undo);
            if (!able.length) { toast('This cannot be undone here. Open the entry to change or void it.', 'error'); return; }
            const mailed = able.some(i => i.steps.some(s => s.path.endsWith('/email') && s.state === 'applied'));
            const what = able.length === 1 ? able[0].title : `${able.length} items`;
            if (!await askConfirm(`Undo ${what}? The entries are voided and stay on record.${mailed ? ' The email that went out cannot be called back.' : ''}`, { danger: true })) return;
            asked = true;
            let left = 0;
            let why = '';
            for (const i of able) {
                try {
                    const said = await API.post(`/edition/proposals/${encodeURIComponent(i.ref)}/undo`, null);
                    if (said.state === 'undone') continue;
                    why = said.reason;
                } catch (err) { why = err.message; }
                left += 1;
            }
            if (left) toast(able.length === 1 ? why : `${able.length - left} of ${able.length} undone. ${why}`, 'error');
            else toast(`Undone: ${what}`);
        });
        if (!asked) return;
        // the next paper is open already when the one before it is undone
        if (App.dialogOpen() && EditionInbox._item && !refs.includes(EditionInbox._item.ref)) {
            EditionInbox._last = null;
            EditionInbox._stale = true;
            const said = $('#ed-last');
            if (said) said.textContent = 'Undone.';
            return;
        }
        EditionInbox._close();
        await EditionInbox._again(refs[0]);
    },

    // -------------------------------------------------- one item's dialog

    async view(ref) {
        const i = await API.get(`/edition/proposals/${encodeURIComponent(ref)}`);
        i.title = EditionInbox._title(i);
        if (i.kind === 'statement') return EditionStatements.view(i);
        let paper = null;
        let missing = '';
        if (i.document) paper = await EditionPaper.load(i.document).catch(err => {
            missing = err.status === 404 && App.isLocked() ? 'You can see it once its entry is in the books.' : err.message;
        });
        const lists = paper && EditionInbox._open(i) ? await EditionInbox._lists(i) : null;
        EditionInbox._item = i;
        EditionInbox._paper = paper;
        const form = `<form id="ed-item" class="ed-item" data-ref="${escapeHtml(i.ref)}"${paper ? ' data-enter-submits' : ''} onsubmit="EditionInbox.submit(event)">
            ${missing ? `<p class="note--caution ed-note">The paper cannot be shown here. ${escapeHtml(missing)}</p>` : ''}${paper && EditionInbox._open(i) ? EditionDocuments.notShownHtml(paper, 'ed-part ') : ''}${EditionInbox._itemHtml(i, paper, lists)}</form>`;
        EditionInbox._show(i.title, paper ? `<div class="ed-beside">${EditionPaper.html(paper)}${form}</div>` : form, !!paper);
        if (!paper) return undefined;
        EditionPaper.draw();
        const box = $('.ed-beside');
        box.addEventListener('focusin', e => EditionInbox._pointAt(e.target));
        for (const type of ['input', 'change']) box.addEventListener(type, () => EditionInbox._touched());
        // where there is room for both, the work starts at the entry
        if (!$('.ed-paper__fold').offsetParent) setTimeout(() => focusFor($('#ed-item input:not([type="hidden"]), #ed-item select, #ed-item button'), _byKeyboard()), 0);
        return undefined;
    },

    _show(title, html, wide) {
        openModal(title, html, { wide, onClose: () => { if (EditionInbox._stale) setTimeout(() => EditionInbox._again(EditionInbox._item && EditionInbox._item.ref), 0); } });
        EditionInbox._shownAt = Date.now();
    },

    // a yes, a change or a "not this" is still to be said
    _open(i) { return ['ready', 'needs_you', 'failed'].includes(i.state) && !i.steps.some(s => s.state === 'undone'); },

    _itemHtml(i, paper, lists) {
        const part = (title, html) => (html ? `<section class="ed-part"><h3>${title}</h3>${html}</section>` : '');
        const list = (rows, cls = '') => (rows && rows.length ? `<ul class="${cls}">${rows.map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul>` : '');
        const card = i.card;
        const steps = card.steps && card.steps.length
            ? `<ol>${card.steps.map(s => {
                const kept = i.steps.find(k => k.position === s.position);
                const word = kept && { applied: 'done', failed: 'did not go through', unclear: 'not known', undone: 'undone' }[kept.state];
                return `<li>${escapeHtml(s.title)}${word ? ` <strong>(${word})</strong>` : ''}</li>`;
            }).join('')}</ol>` : '';
        const does = part('What it does to your books', list(card.lines) + list(card.notes, 'ed-notes'));
        const checks = part('What was checked', EditionInbox._checksHtml(i.checks));
        const order = part('In this order', steps);
        // beside its paper the entry is open to change, and what was checked
        // stands right under the fields
        return `${EditionInbox._lastHtml()}${EditionInbox._stateHtml(i)}
            ${i.note && i.origin === 'schedule' && !(i.reason || '').startsWith(i.note) ? `<p class="note--caution ed-note">${escapeHtml(i.note)}</p>` : ''}
            ${lists ? EditionInbox._fieldsHtml(i, paper, lists) + checks + does + order : does + order + checks}
            ${card.rows && card.rows.length ? `<details class="ed-part"${!lists && ['ready', 'needs_you', 'failed'].includes(i.state) ? ' open' : ''}><summary>Everything in it</summary>
                <dl class="ed-facts">${card.rows.map(r => `<dt>${escapeHtml(r.label)}</dt><dd>${escapeHtml(r.value)}</dd>`).join('')}</dl></details>` : ''}
            <p class="ed-part">${EditionInbox._from(i, true)}${i.note && i.origin !== 'schedule' ? ` ${i.origin === 'bank' ? 'The bank wrote' : 'It wrote'}: <q>${escapeHtml(i.note)}</q>` : ''}</p>
            ${EditionInbox._endHtml(i)}`;
    },

    // the end of every item's form: its history, the password and the buttons
    _endHtml(i) {
        return `<details class="ed-part"><summary>History</summary><ul>${i.history.map(EditionInbox._eventHtml).join('')}</ul></details>
            <div id="ed-password" class="form-group ed-part" hidden><label for="ed-password-field">Your password</label>
                <input type="password" id="ed-password-field" autocomplete="current-password" aria-describedby="ed-password-help">
                <span id="ed-password-help" class="ed-meta">Payments, voids and journal entries ask for it. You are not asked again for 15 minutes.</span></div>
            <p id="ed-error" class="ed-error" role="alert"></p>
            <div class="form-actions ed-actions">${EditionInbox._actionsHtml(i)}</div>`;
    },

    // ------------------------------------------- an entry beside its paper

    // What is empty and may stay so is one click away: a new vendor alone
    // has ten such fields.
    _fieldsHtml(i, paper, lists) {
        const rows = i.card.fields.map((f, n) => [f, EditionInbox._fieldHtml(f, n, lists[f.type], i.checks, paper)]);
        // "a vendor you have already" belongs beside the new one's name
        const known = rows.findIndex(([f]) => f.key === 'paper.vendor_id');
        if (known > 1) rows.splice(1, 0, ...rows.splice(known, 1));
        // and a new vendor's name beside the list it is not in
        const fresh = rows.findIndex(([f]) => f.key === 'paper.new_vendor');
        const list = rows.findIndex(([f]) => f.type === 'vendor' && !f.key.startsWith('paper.'));
        if (fresh >= 0 && list >= 0) {
            const [row] = rows.splice(fresh, 1);
            rows.splice(list < fresh ? list + 1 : list, 0, row);
        }
        const first = ([f]) => f.required || f.key.startsWith('paper.') || EditionInbox._was(f) !== '' || EditionInbox._wrong(f, i.checks);
        const more = rows.filter(r => !first(r));
        return `<div class="ed-part"><div class="form-grid" data-amount-form>${rows.filter(first).map(r => r[1]).join('')}</div>
            ${more.length ? `<details class="ed-more-fields"><summary>More to fill in</summary><div class="form-grid" data-amount-form>${more.map(r => r[1]).join('')}</div></details>` : ''}</div>`;
    },

    _pointAt(el) {
        const group = el.closest('[data-field]');
        if (!group) return;
        const f = EditionInbox._item.card.fields[Number(group.dataset.field)];
        EditionPaper.mark(EditionPaper.said(EditionInbox._paper, f, !!EditionInbox._wrong(f, EditionInbox._item.checks)));
    },

    // A field that says something else than the item: the main button saves
    // first, and the yes is asked for what is then shown.
    _touched() {
        const button = $('#ed-item [type="submit"]');
        const i = EditionInbox._item;
        EditionInbox._newVendor(i);
        EditionInbox._usualCategory(i);
        if (!button || EditionInbox._busy) return;
        const changes = EditionInbox._changes(i);
        const changed = Object.keys(changes).length > 0;
        // "Choose a category." has no place under a category just chosen
        i.card.fields.forEach((f, n) => { const why = $(`#ed-field-${n}-why`); if (why) why.hidden = f.key in changes; });
        const text = changed ? 'Save the change' : EditionInbox._yesText(i);
        if (button.textContent === text) return;
        button.textContent = text;
        button.disabled = !changed && i.checks.some(c => c.level === 'stop');
        button.title = '';
        SaveKeys.label($('#modal-body'));
    },

    // With a new vendor's name written, none has to be chosen from the list.
    _newVendor(i) {
        const at = i.card.fields.findIndex(f => f.key === 'paper.new_vendor');
        const list = i.card.fields.findIndex(f => f.type === 'vendor' && !f.key.startsWith('paper.'));
        const box = $(`#ed-field-${list}`);
        if (at < 0 || !box) return;
        box.required = i.card.fields[list].required && !$(`#ed-field-${at}`).value.trim();
    },

    // The usual category chosen for a new vendor is the one of what they are
    // added for, and is shown there, until another one is chosen for that.
    _usualCategory(i) {
        const fields = i.card.fields;
        const usual = $(`#ed-field-${fields.findIndex(f => f.key.endsWith('.body.default_expense_account_id'))}`);
        const own = fields.findIndex(f => /\.body\.(expense_account_id|lines\.0\.account_id)$/.test(f.key));
        const box = $(`#ed-field-${own}`);
        if (!usual || !box || EditionInbox._was(fields[own]) !== '') return;
        if (box.value !== '' && box.value !== box.dataset.usual) return;
        if (box.value === usual.value) return;
        box.value = usual.value;
        box.dataset.usual = usual.value;
        // the search box over a long list shows what is chosen
        box.dispatchEvent(new Event('change'));
    },

    // Said over the buttons, which lie over the end of a long form: there it
    // would be behind them, or out of sight.
    _fault(text) {
        const at = $('#ed-error');
        at.textContent = text;
        if (text) at.scrollIntoView({ block: 'center' });
    },

    // true: it was saved
    async _saveBeside(button, fields, said = 'Changed. Look at it again, then say yes.', fault = why => why) {
        const i = EditionInbox._item;
        let saved = false;
        await EditionInbox._doing(button, async () => {
            $('#ed-error').textContent = '';
            try {
                await API.post(`/edition/proposals/${encodeURIComponent(i.ref)}/change`, { content_hash: i.content_hash, fields });
            } catch (err) {
                // another card may have taken its place: the list is drawn again
                if (err.status === 409) EditionInbox._stale = true;
                EditionInbox._fault(fault(err.message));
                return;
            }
            EditionInbox._stale = true;
            saved = true;
            const now = await API.get(`/edition/proposals/${encodeURIComponent(i.ref)}`);
            const lists = await EditionInbox._lists(now);
            EditionInbox._item = now;
            EditionInbox._last = null;
            // the paper stays as it is: its page, its size, how it is turned
            $('#modal-title').textContent = now.title;
            $('#ed-item').innerHTML = EditionInbox._itemHtml(now, EditionInbox._paper, lists);
            SaveKeys.label($('#modal-body'));
            EditionInbox._shownAt = Date.now();
            toast(said);
            const yes = $('#ed-item [type="submit"]');
            focusFor(yes.disabled ? $('#ed-item [aria-describedby*="-why"]') || $('#ed-item input') : yes, _byKeyboard());
        });
        return saved;
    },

    // The next one that belongs with it, as the list has them: of the same
    // wish, or the next paper. None after the last.
    _next(ref) {
        const at = EditionInbox._order.findIndex(i => i.ref === ref);
        const me = EditionInbox._order[at];
        if (!me) return null;
        const next = EditionInbox._order.slice(at + 1).find(i => (me.wish ? i.wish === me.wish : me.document && i.document && !i.wish));
        return next ? next.ref : null;
    },

    _yesText(i) {
        if (i.state === 'failed') return 'Try again';
        if (i.kind === 'statement') return EditionStatements.yesText();
        return EditionInbox._next(i.ref) ? 'Yes and next' : 'Yes';
    },

    // The dialog stays and holds the next one; the list under it is drawn
    // again when the dialog closes.
    async _goOn(ref) {
        const next = EditionInbox._next(ref);
        if (!next) {
            EditionInbox._close();
            await EditionInbox._again(ref);
            return;
        }
        try {
            await EditionInbox.view(next);
            EditionInbox._wentOn = Date.now();
            App.documentAddress(`#/inbox/${next}`);
        } catch (err) {
            EditionInbox._close();
            toast(err.message, 'error');
            await EditionInbox._again(ref);
        }
    },

    // What was typed is saved with the item: later is not never.
    async later(button) {
        const i = EditionInbox._item;
        const fields = EditionInbox._paper ? EditionInbox._changes(i) : {};
        if (Object.keys(fields).length && !await EditionInbox._saveBeside(button, fields, 'Your changes are saved with it.',
            why => `Not saved yet: ${why} Put that right, or press Close to leave this one as it was.`)) return;
        await EditionInbox._goOn(i.ref);
    },

    _lastHtml() {
        const last = EditionInbox._last;
        EditionInbox._last = null;
        return last ? `<p id="ed-last" class="note--ok ed-note" role="status">${escapeHtml(last.text)}${last.refs.length
            ? ` <button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionInbox.undo(['${last.refs[0]}'])">Undo</button>` : ''}</p>` : '';
    },

    _stateHtml(i) {
        const say = (kind, text) => `<p class="${kind} ed-note">${escapeHtml(text)}</p>`;
        const by = EditionInbox._by(i);
        const links = EditionInbox._links(i);
        if (i.state === 'ready') return say('note--ok', 'Ready. Every check passed.');
        if (i.state === 'applied') return say(i.reason ? 'note--alert' : 'note--ok', i.reason || `Done. ${by}`) + links;
        if (i.state === 'rejected') return say('note--plain', `Not this. ${i.reason ? `${i.reason} ` : ''}${by}${i.steps.some(s => s.state === 'applied') ? '' : ' Nothing was entered.'}`) + links;
        if (i.state === 'replaced') {
            const by = (i.history.filter(e => e.event === 'replaced').pop() || { data: {} }).data.by;
            return say('note--plain', EditionInbox._why(i)) + (by ? `<p class="ed-links"><a href="#/inbox/${escapeHtml(by)}">Look at the new card</a></p>` : '');
        }
        if (i.state === 'undone') return say('note--plain', `Undone. ${i.reason ? `${i.reason} ` : ''}${by}`) + links;
        if (i.state === 'unclear') {
            // the invoice is in the books whether or not its email went out
            const find = i.steps.some(EditionInbox._mailUnclear) ? 'Find out whether the customer has the email' : 'Look in your books first';
            return say('note--alert', EditionInbox._why(i))
                + `<p class="ed-part">${find}, then say what you found. Nothing is sent again by itself.</p>` + links;
        }
        return say(i.state === 'failed' || i.checks.some(c => c.level === 'stop') ? 'note--alert' : 'note--caution', EditionInbox._why(i)) + links;
    },

    _mailUnclear(s) { return s.state === 'unclear' && s.path.endsWith('/email'); },

    // A name can end in a full stop itself: "New vendor: Print Co."
    _stop(text) { return text.endsWith('.') ? text : `${text}.`; },

    // The date a schedule's card would make an invoice for. A card that only
    // sends the email of one already made has none to skip, nor has one the
    // schedule does not stand at: the server skips its next date only.
    _makes(i) {
        if (i.checks.some(c => ['later', 'not_next', 'ended', 'paused'].includes(c.code))) return null;
        if (i.origin !== 'schedule' || !i.steps.some(s => s.path.endsWith('/generate') && s.state !== 'applied' && s.state !== 'undone')) return null;
        return String(i.subject || '').split(':')[2] || null;
    },

    // To each record it made; for an unclear one with none known, to the list
    // the record would be in.
    _links(i) {
        const found = new Map();
        for (const s of i.steps) {
            if (s.path === '/api/recurring') {
                if (s.state === 'applied') found.set('#/recurring', `Open the recurring ${T('invoices')}`);
                continue;
            }
            const place = EditionInbox.RECORDS[s.path.split('/')[2]];
            if (!place) continue;
            const [table, page, word] = place;
            const made = (s.records || []).find(r => r[0] === table);
            if (made && s.state !== 'waiting') found.set(`${page}/${Number(made[1])}`, `Open the ${word()}`);
            else if (s.state === 'unclear' && !EditionInbox._mailUnclear(s)) found.set(page === '#/bill-payments' ? '#/bills' : page, `Look for the ${word()}`);
        }
        return found.size ? `<p class="ed-links">${[...found].map(([href, text]) => `<a href="${href}">${text}</a>`).join(' ')}</p>` : '';
    },

    _checksHtml(checks) {
        const marks = { ok: ['&#10003;', 'Passed'], look: ['!', 'Look at this'], stop: ['&#10007;', 'Must be changed'] };
        if (!checks.length) return '';
        const order = ['stop', 'look', 'ok'];
        return `<ul class="ed-checks">${[...checks].sort((a, b) => order.indexOf(a.level) - order.indexOf(b.level)).map(c => {
            const [mark, name] = marks[c.level];
            // a link may lead to another page only: never what a check quotes
            const links = (c.links || []).filter(l => /^#\//.test(l.hash)).map(l => ` <a href="${escapeHtml(l.hash)}">${escapeHtml(l.text)}</a>`).join('');
            return `<li class="ed-check--${c.level}"><span class="ed-mark" role="img" aria-label="${name}">${mark}</span><span>${escapeHtml(c.text)}${links}</span></li>`;
        }).join('')}</ul>`;
    },

    _eventHtml(e) {
        const who = e.actor === 'system' ? 'PraxeumBooks' : escapeHtml(e.actor || 'PraxeumBooks');
        const why = e.data && (e.data.reason || e.data.problem || e.data.why);
        const words = {
            proposed: `Prepared by ${who}`,
            changed: `Changed by ${who}`,
            approved: `${who} said yes`,
            applied: 'Done',
            failed: 'It did not go through',
            unclear: 'Not known whether it went through',
            rejected: `${who} said not this`,
            resolved: `${who} looked: it ${e.data && e.data.went_through ? 'went through' : 'did not go through'}`,
            undone: `Undone by ${who}`,
            undo_stopped: 'Not all of it could be undone',
            replaced: `Filled in by ${who}, on a card that took the place of this one`,
            back: 'Here again, because you said "Not this" to the card that took its place',
            bank_line: `Its line on your bank page was found: ${escapeHtml((e.data && e.data.line) || '')}`,
        }[e.event];
        return words ? `<li>${EditionInbox._when(e.at)}: ${words}${why ? `. ${escapeHtml(why)}` : ''}</li>` : '';
    },

    _actionsHtml(i) {
        const close = '<button type="button" class="btn btn-secondary" onclick="closeModal()">Close</button>';
        const act = (label, call, cls = 'btn-secondary') => `<button type="button" class="btn ${cls}" data-write onclick="${call}">${label}</button>`;
        if (['applied', 'rejected'].includes(i.state)) return (i.can_undo ? act('Undo', 'EditionInbox.undo([EditionInbox._item.ref])') : '') + close;
        if (i.state === 'unclear') return close + act('It did not', 'EditionInbox.resolve(this, false)') + act('It went through', 'EditionInbox.resolve(this, true)', 'btn-primary');
        if (!['ready', 'needs_you', 'failed'].includes(i.state)) return close;
        const stop = i.checks.find(c => c.level === 'stop');
        const takenBack = i.steps.some(s => s.state === 'undone');
        // beside its paper the entry's fields are open as they are, and a statement's lines are
        const change = !takenBack && !EditionInbox._paper && i.kind !== 'statement' && (i.card.fields || []).length;
        return close + (EditionInbox._next(i.ref) ? act('Decide later', 'EditionInbox.later(this)') : '')
            + (i.can_undo ? act('Undo what was done', 'EditionInbox.undo([EditionInbox._item.ref])') : '')
            + act('Not this', 'EditionInbox.reject(this)')
            + (EditionInbox._makes(i) ? act('Skip this one', 'EditionInbox.skip(this)') : '')
            + (change ? act('Change', 'EditionInbox.change()', stop ? 'btn-primary' : 'btn-secondary') : '')
            // once a part was taken back, going on would enter that part again
            + (takenBack ? ''
                : `<button type="submit" class="btn btn-primary" data-write${stop ? ` disabled title="${escapeHtml(stop.text)}"` : ''}>${EditionInbox._yesText(i)}</button>`);
    },

    // the list is drawn again by whoever closes it
    _close() {
        EditionInbox._stale = false;
        if (App.dialogOpen() && $('#ed-item')) closeModal();
    },

    // A decision made in the dialog: done, it closes and the list goes on
    // with the next one; not done, it says why and shows the item as it is.
    async _decide(button, send, done) {
        const i = EditionInbox._item;
        await EditionInbox._doing(button, async () => {
            const said = await send(encodeURIComponent(i.ref), i);
            if (said === null) return;
            if (said.state !== done) {
                await App.refresh();
                toast(said.reason || 'It did not go through.', 'error');
                return;
            }
            if (done === 'applied' && EditionInbox._next(i.ref)) {
                // said in the next one's dialog: a message in the corner would lie over its buttons
                EditionInbox._last = { text: EditionInbox._stop(`Done: ${i.title}`), refs: EditionInbox.FOR_GOOD.includes(i.kind) ? [] : [i.ref] };
                await EditionInbox._goOn(i.ref);
                EditionInbox._stale = true;
                return;
            }
            EditionInbox._close();
            if (done === 'applied') EditionInbox._saidYes(`Done: ${i.title}`, [i]);
            else EditionInbox._saidNo(i, said.back);
            await EditionInbox._again(said.back || i.ref);
        });
    },

    // "Not this" moves no schedule on: without this the next one would wait
    // behind a date nobody sees any more.
    // `back`: the app's own card of the paper is there again.
    _saidNo(i, back) {
        const date = EditionInbox._makes(i);
        // "not_next": its invoice was made in another way, and is in the books
        const entered = i.steps.some(s => s.state === 'applied') || i.checks.some(c => c.code === 'not_next');
        const text = `${EditionInbox._stop(`Not this: ${i.title}`)}${entered ? '' : ' Nothing was entered.'}${back ? ' The card PraxeumBooks made of this paper is back.' : ''}`;
        if (!date) toast(text);
        else toastAction(`${text} The schedule waits at ${formatDate(date)} until this one is skipped.`, 'Skip it', () => EditionInbox.skip({}, i), 15000);
    },

    submit(e) {
        e.preventDefault();
        const field = $('#ed-password-field');
        const button = e.target.querySelector('[type="submit"]');
        if (EditionInbox._paper) {
            const fields = EditionInbox._changes(EditionInbox._item);
            if (Object.keys(fields).length) return EditionInbox._saveBeside(button, fields);
        }
        // The second press of a double click, or Enter held down, lands on
        // the next one's yes before anybody has seen it.
        if (Date.now() - (EditionInbox._item.document ? EditionInbox._shownAt : EditionInbox._wentOn) < EditionInbox.TOO_SOON) return null;
        return EditionInbox._decide(button, async (ref, i) => {
            try {
                return await API.post(`/edition/proposals/${ref}/approve`, { content_hash: i.content_hash, password: field.value || null });
            } catch (err) {
                // what the server says when it wants the password, or it was wrong
                if (!(err.status === 403 && /\byour password\b/i.test(err.message))) return { state: 'failed', reason: err.message };
                $('#ed-password').hidden = false;
                const why = field.value ? err.message : '';
                field.value = '';
                field.focus();
                EditionInbox._fault(why);
                return null;
            }
        }, 'applied');
    },

    reject(button) {
        return EditionInbox._decide(button, (ref, i) => API.post(`/edition/proposals/${ref}/reject`, { content_hash: i.content_hash }), 'rejected');
    },

    async resolve(button, went) {
        const i = EditionInbox._item;
        await EditionInbox._doing(button, async () => {
            const said = await API.post(`/edition/proposals/${encodeURIComponent(i.ref)}/resolve`, { went_through: went });
            if (said.state !== 'applied') { await App.refresh(); return; }
            EditionInbox._close();
            toast(`Done: ${i.title}`);
            await EditionInbox._again(i.ref);
        });
    },

    // subject: "recurring:<schedule>:<date>"
    async skip(button, i = EditionInbox._item) {
        const [, id, occurrence] = String(i.subject || '').split(':');
        const done = await EditionSchedules.skipOne(id, occurrence, button);
        if (!done) return;
        EditionInbox._close();
        await EditionInbox._again(i.ref);
    },

    // --------------------------------------------------------- Change

    async _lists(i) {
        const lists = {};
        await Promise.all(Object.entries(EditionInbox.PICK).filter(([type]) => i.card.fields.some(f => f.type === type))
            .map(async ([type, [path, name]]) => { lists[type] = (await API.get(path)).map(r => [String(r.id), name(r)]); }));
        return lists;
    },

    PICK: {
        account: ['/accounts', a => accountWords(a)],
        vendor: ['/vendors?active_only=true', v => v.name],
        customer: ['/customers?active_only=true', c => customerLabel(c)],
        item: ['/items?active_only=true', x => x.name],
    },

    async change() {
        const i = EditionInbox._item;
        let lists;
        try { lists = await EditionInbox._lists(i); } catch (err) { toast(err.message, 'error'); return; }
        openModal(`Change: ${i.title}`, `<form id="ed-change" onsubmit="EditionInbox.saveChange(event)" data-amount-form>
            <div class="form-grid">${i.card.fields.map((f, n) => EditionInbox._fieldHtml(f, n, lists[f.type], i.checks)).join('')}</div>
            <p id="ed-error" class="ed-error" role="alert"></p>
            <div class="form-actions">
                <button type="button" class="btn btn-secondary" onclick="App.refresh()">Cancel</button>
                <button type="submit" class="btn btn-primary" data-write>Save the change</button>
            </div></form>`);
    },

    // What the item holds, as its field holds it: '' when nothing was sent.
    _was(f) {
        const value = f.value === null || f.value === undefined ? '' : String(f.value);
        // an assistant may write yes as "1" or "yes", and the app takes it so
        return f.type === 'yesno' && value ? String(/^(true|t|1|yes|y|on)$/i.test(value)) : value;
    },

    _wrong(f, checks) { return checks.find(c => c.field === f.key && c.level !== 'ok'); },

    _fieldHtml(f, n, list, checks, paper = null) {
        const id = `ed-field-${n}`;
        const value = EditionInbox._was(f);
        const said = EditionInbox._wrong(f, checks);
        const printed = paper && EditionPaper.said(paper, f, !!said);
        const text = printed && printed.printed;
        const told = [said && `${id}-why`, text && `${id}-paper`].filter(Boolean).join(' ');
        const attrs = `id="${id}"${f.required ? ' required' : ''}${told ? ` aria-describedby="${told}"` : ''}`;
        let field;
        if (list) {
            const there = list.some(([v]) => v === value);
            field = `<select ${attrs}><option value="">${f.required ? 'Select...' : 'None'}</option>${!there && value ? `<option value="${escapeHtml(value)}" selected>(as it is now)</option>` : ''}${list.map(([v, name]) =>
                `<option value="${escapeHtml(v)}"${v === value ? ' selected' : ''}>${escapeHtml(name)}</option>`).join('')}</select>`;
        } else if (f.type === 'often') {
            field = `<select ${attrs} data-no-search>${f.choices.map(([v, name]) => `<option value="${escapeHtml(v)}"${v === value ? ' selected' : ''}>${escapeHtml(name)}</option>`).join('')}</select>`;
        } else if (f.type === 'yesno') {
            // nothing was sent: the app then uses the company's own setting
            const choices = [...(value ? [] : [['', 'Your usual setting']]), ['true', 'Yes'], ['false', 'No']];
            field = `<select ${attrs} data-no-search>${choices.map(([v, name]) => `<option value="${v}"${v === value ? ' selected' : ''}>${name}</option>`).join('')}</select>`;
        } else if (f.type === 'longtext') {
            field = `<textarea ${attrs}>${escapeHtml(value)}</textarea>`;
        } else {
            const kind = { date: 'type="date"', money: 'type="number" step="any" class="money"' }[f.type] || 'type="text"';
            field = `<input ${kind} ${attrs} value="${escapeHtml(value)}">`;
        }
        return `<div class="form-group${f.type === 'longtext' ? ' full-width' : ''}" data-field="${n}"><label for="${id}">${escapeHtml(f.label)}${f.required ? ' *' : ''}</label>${field}
            ${said ? `<span id="${id}-why" class="ed-why">${escapeHtml(said.text)}</span>` : ''}
            ${text ? `<span id="${id}-paper" class="ed-meta">${printed.there === false ? 'The AI read' : 'On the paper'}: ${escapeHtml(text)}</span>` : ''}</div>`;
    },

    // what the fields on the page say that the item does not
    _changes(i) {
        const fields = {};
        i.card.fields.forEach((f, n) => {
            const el = $(`#ed-field-${n}`);
            const was = EditionInbox._was(f);
            const now = el ? el.value : was;
            // 86.6 and 86.60 are one amount
            if (now === was || (f.type === 'money' && now && was && Number(now) === Number(was))) return;
            if (f.type === 'yesno') fields[f.key] = now === 'true';
            else if (now === '') fields[f.key] = null;
            else fields[f.key] = EditionInbox.PICK[f.type] ? Number(now) : now;
        });
        return fields;
    },

    async saveChange(e) {
        e.preventDefault();
        const i = EditionInbox._item;
        const fields = EditionInbox._changes(i);
        if (!Object.keys(fields).length) { App.refresh(); return; }
        await EditionInbox._doing(e.target.querySelector('[type="submit"]'), async () => {
            try {
                await API.post(`/edition/proposals/${encodeURIComponent(i.ref)}/change`, { content_hash: i.content_hash, fields });
            } catch (err) {
                $('#ed-error').textContent = err.message;
                return;
            }
            toast('Changed. Look at it again, then say yes.');
            await App.refresh();
        });
    },

    // --------------------------------------------------------- Limits

    async showLimits() {
        try {
            const now = await API.get('/edition/settings');
            openModal('Inbox limits', `<form id="ed-limits" onsubmit="EditionInbox.saveLimits(event)" data-amount-form>
                <div class="form-grid">
                    <div class="form-group"><label for="ed-batch-total">One yes covers at most *</label>
                        <input type="number" class="money" id="ed-batch-total" data-field="batch_total" step="any" required value="${escapeHtml(now.batch_total)}" aria-describedby="ed-batch-total-help">
                        <span id="ed-batch-total-help" class="ed-meta">For several Ready items together.</span></div>
                    <div class="form-group"><label for="ed-password-from">Ask for the password from</label>
                        <input type="number" class="money" id="ed-password-from" data-field="password_from" step="any" value="${escapeHtml(now.password_from || '')}" aria-describedby="ed-password-from-help">
                        <span id="ed-password-from-help" class="ed-meta">Payments, voids and journal entries below this amount go through without it. Leave it empty to be asked every time.</span></div>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal()">Cancel</button>
                    <button type="submit" class="btn btn-primary">Save</button>
                </div></form>`);
        } catch (err) { toast(err.message, 'error'); }
    },

    async saveLimits(e) {
        e.preventDefault();
        await EditionInbox._doing(e.target.querySelector('[type="submit"]'), async () => {
            try {
                await API.put('/edition/settings', { batch_total: $('#ed-batch-total').value, password_from: $('#ed-password-from').value || null }, { readOnly: true });
            } catch (err) {
                AmountProblem.show(e.target, err);
                throw err;
            }
            closeModal();
            toast('Limits saved');
            await App.navigate(location.hash);
        });
    },

    // ------------------------------------------- the menu entry's number

    // Quiet: API.revalidate never puts up the sign-in and never announces a
    // change. The entry is offered once the server has answered for this
    // sign-in: a role it refuses never sees it.
    async count() {
        const r = await API.revalidate('/edition/count', EditionInbox._tag);
        if (r.status !== 200 || !r.body || typeof r.body.waiting !== 'number') return;
        EditionInbox._tag = r.etag;
        EditionInbox._offer();
        const n = r.body.waiting;
        const link = $('#sidebar .nav-link[data-page="inbox"]');
        const badge = link && link.querySelector('.ed-count');
        if (!badge) return;
        badge.hidden = !n;
        badge.dataset.n = n > 99 ? '99+' : String(n);
        if (n) link.setAttribute('aria-label', `Inbox, ${n} waiting`);
        else link.removeAttribute('aria-label');
        EditionInbox._news(n);
    },

    // Hidden by the sidebar's own mark, so no other pass shows it.
    _offer() {
        const hidden = ['inbox', 'documents'].map(p => $(`#sidebar .nav-link[data-page="${p}"]`)?.closest('li')).filter(li => li && li.dataset.hiddenKind);
        if (!hidden.length) return;
        for (const li of hidden) li.dataset.hiddenKind = '';
        App.syncSidebarHidden();
    },

    // Something came or went while the list is open: said, not drawn, so no
    // button moves from under the pointer.
    _news(n) {
        const page = $('#ed-open');
        if (!page || EditionInbox._busy) return;
        const line = $('#ed-news');
        line.hidden = Number(page.dataset.waiting) === n;
        line.innerHTML = line.hidden ? '' : 'The Inbox has changed. <button type="button" class="btn btn-sm btn-secondary" onclick="App.navigate(location.hash)">Show it</button>';
    },
};

Edition.install('the Inbox', () => {
    App.routes['/inbox'] = { page: 'inbox', label: 'Inbox', render: (_id, query) => EditionInbox.render(query), mount: () => EditionInbox.mount() };
    App.routes['/inbox/:id'] = { page: 'inbox', label: 'Inbox item', document: true,
        render: (ref) => App.withDocument(() => EditionInbox.render(), () => EditionInbox.view(ref)), mount: () => EditionInbox.mount() };
    FastRack.CATALOG.splice(1, 0, { id: 'edition_inbox', label: 'Inbox', kind: 'nav', target: '#/inbox', page: 'inbox', write: true });
    // above Dashboard: the number is the first thing to see
    $('#sidebar .nav-link[data-page="dashboard"]').closest('li').insertAdjacentHTML('beforebegin', `<li data-write data-hidden-kind="1" hidden>
        <a href="#/inbox" class="nav-link" data-page="inbox"><span class="nav-icon" aria-hidden="true">&#9745;</span>
        Inbox<span class="ed-count" hidden></span></a></li>`);
    const count = () => EditionInbox.count();
    document.addEventListener('DOMContentLoaded', count);
    window.addEventListener('focus', count);
    window.addEventListener('slowbooks:books-changed', count);
    // a change made in another window of the same books
    if (typeof BroadcastChannel === 'function') {
        EditionInbox._channel = new BroadcastChannel('slowbooks-books');
        EditionInbox._channel.onmessage = count;
    }
    // what an assistant prepares is made in no window: ask once a minute
    setInterval(() => { if (!document.hidden) count(); }, 60000);
});
