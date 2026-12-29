/* A bank or card statement in the Inbox: its page on the left, its lines on
   the right in groups. A person says what each open line was for; one yes
   puts the statement on the bank page and enters the lines that have a
   category. Whether the statement adds up, and what each line would do, is
   the server's to say (app/edition/statements.py). */

const EditionStatements = {
    _s: null,       // the statement as the server has it
    _open: null,    // the line being decided
    _fix: false,    // its date, words and amount are open too
    _offer: null,   // the line a person just chose a category for
    _lists: null,
    _saving: false,
    _waits: [],     // choices made while the one before is being saved

    // [name, what it means, its name once the statement is decided], in the page's order
    GROUPS: {
        ask: ['Need you', 'No rule and no earlier entry of yours says what these are, or something is unusual. Say what each one was for. One you leave is not entered: it only goes to the bank page.', 'Not entered'],
        post: ['Will be entered', 'With the category shown.', 'With a category'],
        list: ['Bank page only', 'These are not entered. They wait on the bank page, and you can finish them there later.', 'Bank page only'],
        there: ['Already there', 'These are in your books or on the bank page. They are not entered twice.', 'Already there'],
    },
    // what a line lacks before a category can be of use, or never gets one
    NO_CATEGORY: ['no_day', 'unreadable', 'no_account', 'closed', 'unproved'],

    async view(i) {
        const [s, paper, lists] = await Promise.all([
            API.get(`/edition/statements/${encodeURIComponent(i.ref)}`),
            i.document ? EditionPaper.load(i.document).catch(() => null) : null,
            EditionStatements._choices(),
        ]);
        Object.assign(EditionStatements, { _open: null, _fix: false, _offer: null, _lists: lists });
        EditionInbox._paper = null;
        EditionStatements._take(i, s);
        const form = `<form id="ed-item" class="ed-item" data-ref="${escapeHtml(i.ref)}" data-enter-submits onsubmit="EditionStatements.submit(event)">${EditionStatements._html()}</form>`;
        EditionInbox._show(i.title, `<div class="ed-beside">${paper ? EditionPaper.html(paper) : ''}${form}</div>`, true);
        if (paper) EditionPaper.draw();
        $('#ed-item').addEventListener('focusin', e => {
            const line = e.target.closest('[data-line]');
            if (line) EditionStatements._point(Number(line.dataset.line));
        });
        $('#ed-item').addEventListener('keydown', EditionStatements.arrows);
        const start = !EditionStatements._may() ? '#ed-st-top .ed-note' : EditionStatements._known() ? '#ed-st-lines [data-group="ask"] .ed-line' : '#ed-st-account';
        if (!paper || !$('.ed-paper__fold').offsetParent) setTimeout(() => { if ($(start)) focusFor($(start), _byKeyboard()); }, 0);
    },

    // From line to line by the arrows: Tab alone would be 300 presses.
    arrows(e) {
        const by = { ArrowDown: 1, ArrowUp: -1 }[e.key];
        if (!by || !e.target.matches('.ed-line')) return;
        const all = [...$$('#ed-st-lines details[open] .ed-line')];
        const to = all[all.indexOf(e.target) + by];
        if (!to) return;
        e.preventDefault();
        focusFor(to, true);
    },

    // the yes says what it does
    yesText() {
        const n = EditionStatements._s.lines.filter(l => EditionStatements._group(l) === 'post').length;
        return n ? `Enter ${n} ${n === 1 ? 'line' : 'lines'}` : 'Put it on the bank page';
    },

    async _choices() {
        const [accounts, vendors] = await Promise.all([API.get('/accounts'), API.get('/vendors?active_only=true')]);
        return { accounts: accounts.filter(a => a.is_active !== false).map(a => [a.id, accountWords(a)]), vendors: vendors.map(v => [v.id, v.name]) };
    },

    _take(i, s) {
        // a statement's own answer is the newer one: each choice changes it
        Object.assign(i, { content_hash: s.content_hash, checks: s.checks });
        EditionInbox._item = i;
        EditionStatements._s = s;
    },

    _line(n) { return EditionStatements._s.lines.find(l => l.n === n); },
    _group(l) { return EditionStatements.GROUPS[l.fate] ? l.fate : 'ask'; },
    _name(list, id) { const f = EditionStatements._lists[list].find(([v]) => v === id); return f ? f[1] : ''; },
    _day(iso) { return iso ? new Date(`${iso}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) : ''; },
    // whether its account can be chosen: one can be out of use by now
    _known() { const { banks, account } = EditionStatements._s; return banks.some(b => b.id === account.bank_account_id); },
    _may() { return EditionInbox._open(EditionInbox._item) && !App.isLocked(); },

    // ------------------------------------------------------- what is drawn

    _html() {
        const i = EditionInbox._item;
        const groups = Object.keys(EditionStatements.GROUPS).map(EditionStatements._groupHtml).join('');
        return `${EditionInbox._lastHtml()}<div id="ed-st-top">${EditionStatements._topHtml()}</div>
            <p id="ed-st-said" class="ed-note note--plain ed-st-said" role="status" hidden></p>
            <div id="ed-st-lines">${groups}</div>
            ${EditionStatements._may() ? `<details class="ed-part"><summary>Something was read wrong</summary>${EditionStatements._wrongHtml()}</details>` : ''}
            <p class="ed-part">${EditionInbox._from(i)}</p>${EditionInbox._endHtml(i)}`;
    },

    _topHtml() {
        const i = EditionInbox._item;
        const s = EditionStatements._s;
        const a = s.account;
        const open = EditionStatements._may();
        const count = g => s.lines.filter(l => EditionStatements._group(l) === g).length;
        const lines = n => `${n} ${n === 1 ? 'line' : 'lines'}`;
        const sum = sign => s.lines.reduce((t, l) => t + (Math.sign(Number(l.amount)) === sign ? EditionInbox._units(l.amount) : 0), 0) / 10000;
        const checks = EditionInbox._checksHtml(s.checks);
        const stop = s.checks.find(c => c.level === 'stop');
        const said = i.state === 'applied' ? `<p class="${s.lines.some(l => l.error) ? 'note--caution' : 'note--ok'} ed-note" tabindex="-1">Done. ${escapeHtml(i.reason || '')}</p>`
            : !open ? EditionInbox._stateHtml(i)
            : `<p class="${stop ? 'note--alert' : count('ask') ? 'note--caution' : 'note--ok'} ed-note"><strong>${lines(s.lines.length)}: ${count('post')} will be entered, ${count('ask')} ${count('ask') === 1 ? 'needs' : 'need'} you${count('there') ? `, ${count('there')} already there` : ''}.</strong>${stop ? ` ${escapeHtml(stop.text)}` : ''}</p>`;
        const aside = i.state === 'undone' && i.reason ? `<p class="ed-part">${escapeHtml(i.reason)}</p>` : '';
        const done = !open && i.state === 'applied' && s.reconcile;
        const dates = a.start && a.end ? `${formatDate(a.start)} to ${formatDate(a.end)}` : a.end ? `Up to ${formatDate(a.end)}` : '';
        const money = v => (v === null || v === undefined ? 'not printed' : formatCurrency(v));
        return `${said}${aside}${done ? `<p class="ed-links"><a href="#/banking/${Number(done.account_id)}">Open the bank page</a>
                <button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionStatements.reconcile(this)">Reconcile this statement</button></p>` : ''}
            <div class="form-group ed-part"><label for="ed-st-account">Account</label><select id="ed-st-account" data-no-search${open ? '' : ' disabled'} onchange="EditionStatements.account(this)">
                ${EditionStatements._known() ? '' : `<option value="">${open || !a.name ? 'Choose the account...' : escapeHtml(a.name)}</option>`}${s.banks.map(b => `<option value="${Number(b.id)}"${b.id === a.bank_account_id ? ' selected' : ''}>${escapeHtml(b.name)}${b.last4 ? ` (ends in ${escapeHtml(b.last4)})` : ''}</option>`).join('')}</select>
                ${a.last4 ? `<span class="ed-meta">The statement is for an account ending in ${escapeHtml(a.last4)}.</span>` : ''}</div>
            <p class="ed-part">${dates ? `${dates}. ` : ''}${a.card ? 'Owed at the start' : 'Opening'} ${money(a.opening)}, in ${formatCurrency(sum(1))}, out ${formatCurrency(sum(-1))}, ${a.card ? 'owed at the end' : 'closing'} ${money(a.closing)}.</p>
            ${checks ? `<section class="ed-part"><h3>What was checked</h3>${checks}</section>` : ''}`;
    },

    _groupHtml(key) {
        const lines = EditionStatements._s.lines.filter(l => EditionStatements._group(l) === key);
        if (!lines.length) return '';
        const may = EditionStatements._may();
        const [name, means, after] = EditionStatements.GROUPS[key];
        const shut = key === 'there' && !lines.some(l => l.n === EditionStatements._open);
        return `<details class="ed-part ed-st-group" data-group="${key}"${shut ? '' : ' open'}><summary>${may ? name : after} (${lines.length})</summary>
            ${may ? `<p class="ed-lead">${means}</p>` : ''}
            <ul class="ed-lines">${lines.map(EditionStatements._lineHtml).join('')}</ul></details>`;
    },

    // A line is one button; what can be done with it is drawn when it is
    // opened. 300 lists of accounts would be slow, and nobody reads them.
    _lineHtml(l) {
        const open = l.n === EditionStatements._open;
        const category = l.account_id ? escapeHtml(EditionStatements._name('accounts', l.account_id) || l.account) : '';
        // what every line of a group lacks is said once, above them
        const plain = ['no_account', 'no_category'].includes(l.how) && !l.idea;
        const why = l.error || (l.to_do ? l.why : EditionStatements._may() && (open || (!plain && ['ask', 'there'].includes(EditionStatements._group(l)))) ? l.why : '');
        return `<li data-line="${Number(l.n)}"${open ? ' class="ed-line--open"' : ''}>
            <button type="button" class="ed-line" data-readonly-ok aria-expanded="${open}" onclick="EditionStatements.toggle(${Number(l.n)})">
                <span class="ed-line__day">${EditionStatements._day(l.date)}</span>
                <span class="ed-line__who">${escapeHtml(l.payee || l.words || '')}${l.check_no ? ` (check ${escapeHtml(l.check_no)})` : ''}</span>
                <span class="ed-line__what">${category}</span>
                <span class="ed-line__sum">${formatCurrency(l.amount)}</span></button>
            ${why ? `<div class="ed-why">${escapeHtml(why)}</div>` : ''}${open ? EditionStatements._openHtml(l) : ''}</li>`;
    },

    _selectHtml(id, list, value, none) {
        return `<select id="${id}" data-search><option value="">${none}</option>${EditionStatements._lists[list].map(([v, name]) =>
            `<option value="${Number(v)}"${v === value ? ' selected' : ''}>${escapeHtml(name)}</option>`).join('')}</select>`;
    },

    _openHtml(l) {
        const group = EditionStatements._group(l);
        const act = (label, call, more = '') => `<button type="button" class="btn btn-sm btn-secondary" data-write ${more}onclick="EditionStatements.${call}">${label}</button>`;
        const words = l.words && l.words !== l.payee ? `<p>On the page: ${escapeHtml(l.words)}</p>` : '';
        const first = l.was || {};
        const was = Object.keys(first).length ? `<p class="ed-why">You changed this line. On the page PraxeumBooks read: ${[EditionStatements._day(first.date), escapeHtml(first.payee || ''), escapeHtml(first.amount || '')].filter(Boolean).join(', ')}.</p>` : '';
        if (!EditionStatements._may()) return `<div class="ed-line__edit">${words}${was}</div>`;
        const pick = group === 'there' || l.question || EditionStatements.NO_CATEGORY.includes(l.how) ? '' : `<div class="form-group"><label for="ed-st-category">${Number(l.amount) < 0 ? 'What was it for?' : 'Where did it come from?'}</label>
                ${EditionStatements._selectHtml('ed-st-category', 'accounts', l.account_id, 'Choose a category...')}
</div>
            ${l.idea && !l.account_id ? `<p>An idea: <strong>${escapeHtml(l.idea.account)}</strong> ${act('Use it', `choose(${Number(l.idea.account_id)})`)}</p>` : ''}`;
        // of what is on the bank page word for word there is no second one
        const same = l.question ? `<div class="ed-line__do ed-part">${act('Yes, it is the same', "decide('same')", 'id="ed-st-same" ')}${l.how === 'mixed_up' ? '' : act('No, another one', "decide('other')")}</div>`
            : group === 'there' && (['opening', 'match', 'near', 'set_aside'].includes(l.how) || l.decision === 'same') ? act('It is another one', "decide('other')") : '';
        const always = l.how === 'person' && group === 'post' ? act('Always do this?', `always(${Number(l.n)})`) : '';
        const fix = EditionStatements._fix || l.how === 'no_day';
        const correct = !fix ? act('Correct this line', 'fix()') : `<div class="form-grid" data-amount-form>
                <div class="form-group"><label for="ed-st-date">Date</label><input type="date" id="ed-st-date" value="${escapeHtml(l.date || '')}"></div>
                <div class="form-group"><label for="ed-st-amount">Amount</label><input type="number" class="money" step="any" id="ed-st-amount" value="${escapeHtml(l.amount)}" aria-describedby="ed-st-amount-help"><span id="ed-st-amount-help" class="ed-meta">Money out has a minus.</span></div>
                <div class="form-group"><label for="ed-st-payee">Name</label><input type="text" id="ed-st-payee" value="${escapeHtml(l.payee || '')}"></div>
                <div class="form-group"><label for="ed-st-vendor">Vendor in your books</label>${EditionStatements._selectHtml('ed-st-vendor', 'vendors', l.vendor_id, 'None')}</div></div>
            ${act('Save the line', 'saveLine(this)')} ${act('This line is not on the page', 'remove()')}`;
        return `<div class="ed-line__edit" onkeydown="EditionStatements.keys(event)">${words}${was}${same}${pick}
            <div class="ed-line__do">${$('.ed-paper') && l.page ? '<button type="button" class="btn btn-sm btn-secondary ed-paper__fold" data-readonly-ok onclick="EditionPaper.show()">Show it on the page</button>' : ''} ${always} ${pick && group !== 'list' ? act('Bank page only', "decide('list')", 'title="Leave it on the bank page without a category" ') : ''} ${correct}</div></div>`;
    },

    // Under one roof what a person can put right about the reading itself.
    _wrongHtml() {
        const { account: a, removed = [] } = EditionStatements._s;
        const balance = (key, label) => `<div class="form-group"><label for="ed-new-${key}">${label}</label><input type="number" class="money" step="any" id="ed-new-${key}" value="${escapeHtml(a[key] || '')}"></div>`;
        return `<p class="ed-lead">To correct one line, open it above. A line that is on the page and not in the list:</p><div class="form-grid" data-amount-form>
                <div class="form-group"><label for="ed-new-date">Date</label><input type="date" id="ed-new-date" value="${escapeHtml(a.end || '')}"></div>
                <div class="form-group"><label for="ed-new-amount">Amount</label><input type="number" class="money" step="any" id="ed-new-amount" aria-describedby="ed-new-amount-help"><span id="ed-new-amount-help" class="ed-meta">Money out has a minus.</span></div>
                <div class="form-group"><label for="ed-new-payee">Name</label><input type="text" id="ed-new-payee"></div></div>
            <button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionStatements.add()">Add the line</button>
            <p class="ed-lead ed-st-next">The two balances, as the page has them:</p><div class="form-grid" data-amount-form>${balance('opening', 'At the start')}${balance('closing', 'At the end')}</div>
            <button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionStatements.balances()">Save the balances</button>
            ${removed.length ? `<p class="ed-lead ed-st-next">Lines you took out:</p><ul>${removed.map(l => `<li>${EditionStatements._day(l.date)} ${escapeHtml(l.payee)}, ${formatCurrency(l.amount)}
                <button type="button" class="btn btn-sm btn-secondary" data-write aria-label="Put back ${escapeHtml(l.payee)}" onclick="EditionStatements.putBack(${Number(l.n)})">Put it back</button></li>`).join('')}</ul>` : ''}`;
    },

    // ------------------------------------------------------- one line open

    _point(n) {
        const l = EditionStatements._line(n);
        const page = l && l.page && EditionPaper._doc && (EditionPaper._doc.page_list || [])[l.page - 1];
        if (!page || !$('#ed-paper-view') || !l.y) return;  // a line a person added has no place
        const half = page.height * 0.009;  // about a line of small print
        EditionPaper.mark({ page: l.page, box: [page.width * 0.02, l.y - half, page.width * 0.98, l.y + half] });
    },

    // The lines alone are drawn again. `to`: what takes the keyboard.
    _drawLines(to) {
        const box = $('#ed-st-lines');
        const shut = [...box.querySelectorAll('.ed-st-group:not([open])')].map(d => d.dataset.group);
        box.innerHTML = Object.keys(EditionStatements.GROUPS).map(EditionStatements._groupHtml).join('');
        for (const d of box.querySelectorAll('.ed-st-group')) if (shut.includes(d.dataset.group) && !d.querySelector('.ed-line--open')) d.open = false;
        const pick = $('#ed-st-category');
        if (pick) pick.addEventListener('change', () => EditionStatements.choose(Number(pick.value) || null));
        if (!to) return;
        // the type-ahead boxes come a moment after their lists
        setTimeout(() => {
            const el = $(to);
            if (!el) return;
            focusFor(el.matches('select') && el.offsetParent === null ? el.closest('.form-group').querySelector('input') : el, _byKeyboard());
            EditionStatements._inView(el);
        }, 0);
    },

    // what depends on every line: the sums, the checks and what the yes says
    _drawAround() {
        $('#modal-title').textContent = EditionStatements._s.title;
        $('#ed-st-top').innerHTML = EditionStatements._topHtml();
        $('.ed-actions').innerHTML = EditionInbox._actionsHtml(EditionInbox._item);
        SaveKeys.label($('#modal-body'));
    },

    _inView(el) {
        const li = el.closest('[data-line]');
        if (li) li.scrollIntoView({ block: 'nearest' });
    },

    toggle(n) {
        const open = EditionStatements._open === n;
        EditionStatements._open = open ? null : n;
        EditionStatements._fix = false;
        EditionStatements._point(n);
        EditionStatements._drawLines(open ? `[data-line="${n}"] .ed-line` : EditionStatements._start(n));
    },

    // what a line that opens asks for
    _start(n) {
        const l = EditionStatements._line(n);
        if (!EditionStatements._may() || EditionStatements._group(l) === 'there') return `[data-line="${n}"] .ed-line`;
        return l.question ? '#ed-st-same' : l.how === 'no_day' ? '#ed-st-date' : EditionStatements.NO_CATEGORY.includes(l.how) ? `[data-line="${n}"] .ed-line` : '#ed-st-category';
    },

    fix() { EditionStatements._fix = true; EditionStatements._drawLines('#ed-st-date'); },

    // Enter in a line's own boxes saves that line, never the statement.
    keys(e) {
        if (e.key === 'Enter' && e.target.matches('#ed-st-date, #ed-st-amount, #ed-st-payee')) {
            e.preventDefault();
            e.stopPropagation();
            EditionStatements.saveLine(null);
        }
    },

    // ---------------------------------------------------- what is decided

    choose(account) {
        const n = EditionStatements._open;
        const { how, decision } = EditionStatements._line(n);
        // emptied: the person's own choice goes, else the line stays without one
        if (!account) return how === 'person' ? EditionStatements._change([{ n, account_id: null }]) : EditionStatements.decide('list');
        // "bank page only" would win over a category chosen after it
        return EditionStatements._change([{ n, account_id: account, ...(decision === 'list' ? { decision: null } : {}) }], n);
    },

    decide(decision) { return EditionStatements._change([{ n: EditionStatements._open, decision }]); },

    saveLine() {
        const l = EditionStatements._line(EditionStatements._open);
        const now = { date: $('#ed-st-date').value, amount: $('#ed-st-amount').value, payee: $('#ed-st-payee').value.trim(), vendor_id: Number($('#ed-st-vendor').value) || null };
        const change = Object.fromEntries(Object.entries(now).filter(([k, v]) => (k === 'amount' ? Number(v) !== Number(l[k]) : v !== (l[k] ?? (k === 'vendor_id' ? null : '')))));
        if (now.amount === '' || !now.date) { toast('A line needs a date and an amount.', 'error'); return null; }
        if (!Object.keys(change).length) { EditionStatements._fix = false; EditionStatements._drawLines(EditionStatements._start(l.n)); return null; }
        return EditionStatements._change([{ n: l.n, ...change }], null, `[data-line="${l.n}"] .ed-line`);
    },

    async remove() {
        const l = EditionStatements._line(EditionStatements._open);
        if (!await askConfirm(`Take ${l.payee || 'this line'}, ${formatCurrency(l.amount)}, out of this list?`)) return null;
        return EditionStatements._change([], null, '#ed-st-lines summary', { remove: [l.n] });
    },

    add() {
        const [date, amount, payee] = ['date', 'amount', 'payee'].map(k => $(`#ed-new-${k}`).value.trim());
        if (!date || !Number(amount) || !payee) { toast('Fill in the date, the amount and the name.', 'error'); return null; }
        return EditionStatements._change([], null, '#ed-st-lines summary', { add: [{ date, amount, payee, page: EditionPaper._doc ? EditionPaper._n : 1 }] });
    },

    balances() {
        const [opening, closing] = ['opening', 'closing'].map(k => $(`#ed-new-${k}`).value || null);
        return EditionStatements._change([], null, '#ed-st-lines summary', { opening, closing });
    },

    putBack(n) { return EditionStatements._change([{ n, removed: false }], null, `[data-line="${n}"] .ed-line`, { add: [] }); },

    account(select) {
        const id = Number(select.value);
        if (!id) return null;
        return EditionStatements._send('account', { bank_account_id: id }, '#ed-st-account', true);
    },

    // `chosen`: the line a category was chosen for, to offer "always"
    async _change(changes, chosen = null, to = null, more = {}) {
        const { content_hash: seen } = EditionInbox._item;
        await EditionStatements._send('lines', { content_hash: seen, changes, ...more }, to, Object.keys(more).length > 0, chosen);
    },

    async _send(what, body, to, all, chosen = null) {
        const i = EditionInbox._item;
        if (EditionInbox._busy) {
            if (EditionStatements._saving) EditionStatements._waits.push([what, body, to, all, chosen]);
            return;
        }
        EditionInbox._busy = EditionStatements._saving = true;
        let now = null;
        try {
            now = await API.post(`/edition/statements/${encodeURIComponent(i.ref)}/${what}`, body, { readOnly: true });
            EditionInbox._stale = true;
        } catch (err) { toast(err.message, 'error'); }
        // the answer is the statement as it is now; a refusal can mean that it changed
        try { EditionStatements._take(i, now || await API.get(`/edition/statements/${encodeURIComponent(i.ref)}`)); } catch (err) { toast(err.message, 'error'); }
        EditionInbox._busy = EditionStatements._saving = false;
        const waits = EditionStatements._waits.splice(0);
        if (waits.length && now && EditionInbox._item === i) {
            const [next, ...rest] = waits;
            // made on what this page showed; the answer in between is its own
            if (next[1].content_hash) next[1].content_hash = i.content_hash;
            const sent = EditionStatements._send(...next);
            EditionStatements._waits.push(...rest);
            return sent;
        }
        if (waits.length) toast('What you chose after that was not saved either. Choose it again.', 'error');
        if (!$('#ed-item') || EditionInbox._item !== i) return;
        EditionStatements._offer = chosen;
        if (all) {
            EditionStatements._open = null;
            EditionStatements._fix = false;
            $('#ed-item').innerHTML = EditionStatements._html();
            EditionStatements._drawAround();
            if (to) focusFor($(to), _byKeyboard());
            return;
        }
        EditionStatements._goOn(to);
    },

    // The next line that needs a person opens by itself; after the last, the
    // keyboard is at the yes.
    _goOn(to) {
        const { _s: s } = EditionStatements;
        const ask = s.lines.filter(l => EditionStatements._group(l) === 'ask');
        const next = to ? null : ask.find(l => l.n > EditionStatements._open) || ask[0];
        EditionStatements._fix = false;
        EditionStatements._open = next ? next.n : null;
        EditionStatements._drawAround();
        EditionStatements._sayChosen();
        EditionInbox._shownAt = Date.now();
        EditionStatements._drawLines(to || (next ? EditionStatements._start(next.n) : '.ed-actions [type="submit"]'));
        if (next) EditionStatements._point(next.n);
    },

    _sayChosen() {
        const line = $('#ed-st-said');
        const l = EditionStatements._offer && EditionStatements._line(EditionStatements._offer);
        line.hidden = !l || !l.account_id;
        if (line.hidden) return;
        line.innerHTML = `${escapeHtml(l.payee || 'This line')}: ${escapeHtml(l.account)}.
            <button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionStatements.always(${Number(l.n)})">Always do this?</button>`;
    },

    async always(n) {
        const i = EditionInbox._item;
        const line = $('#ed-st-said');
        try {
            const r = await API.post(`/edition/statements/${encodeURIComponent(i.ref)}/always`, { n });
            EditionStatements._offer = null;
            EditionStatements._take(i, await API.get(`/edition/statements/${encodeURIComponent(i.ref)}`));
            if (!$('#ed-st-top') || EditionInbox._item !== i) return;
            // the rule may have decided other lines too
            EditionStatements._drawAround();
            EditionStatements._drawLines(EditionStatements._open ? EditionStatements._start(EditionStatements._open) : '.ed-actions [type="submit"]');
            line.hidden = false;
            line.textContent = r.sentence;
        } catch (err) { toast(err.message, 'error'); }
    },

    // What the reconcile page asks for is on the statement. Nothing is
    // finished by it: a person ticks and closes it there.
    async reconcile(button) {
        await Edition.working(button, async () => {
            let id;
            try { id = (await API.post('/banking/reconciliations', EditionStatements._s.reconcile)).id; } catch (err) {
                id = err.detail && err.detail.existing_id;  // one is open already
                if (!id) throw err;
                await EditionStatements._moveOpen(id);
            }
            await App.navigate(`#/banking/${Number(EditionStatements._s.reconcile.account_id)}`);
            await BankingPage.showReconcileView(id);
        });
    },

    // One reconciliation is open at a time, perhaps another month's. The
    // person says which figures it is to have, as on the Banking page.
    async _moveOpen(id) {
        const { reconcile: now, account } = EditionStatements._s;
        const open = await API.get(`/banking/reconciliations/${Number(id)}/transactions`);
        if (open.statement_date === now.statement_date && Number(open.statement_balance) === Number(now.statement_balance)) return;
        const at = (day, balance) => `${formatDate(day)} with ${formatCurrency(balance)}`;
        if (!await askConfirm(`You are still reconciling ${account.name || 'this account'} up to ${at(open.statement_date, open.statement_balance)}.\n\nUse this statement's day and balance instead: ${at(now.statement_date, now.statement_balance)}? Cancel opens the other one as it is.`)) return;
        await API.put(`/banking/reconciliations/${Number(id)}`, { statement_date: now.statement_date, statement_balance: now.statement_balance });
    },

    // The yes. The dialog stays and says what came of it: a line may have
    // been refused, and the others entered. The keyboard goes to that sentence,
    // so a screen reader says it.
    async submit(e) {
        e.preventDefault();
        const i = EditionInbox._item;
        if (Date.now() - EditionInbox._shownAt < EditionInbox.TOO_SOON) return;
        const button = e.target.querySelector('[type="submit"]');
        await EditionInbox._doing(button, async () => {
            const said = await API.post(`/edition/proposals/${encodeURIComponent(i.ref)}/approve`, { content_hash: i.content_hash, password: null });
            EditionInbox._stale = true;
            if (said.state !== 'applied') toast(said.reason || 'It did not go through.', 'error');
            await EditionInbox.view(i.ref);
            App.dialogAddressed();
        });
    },
};
