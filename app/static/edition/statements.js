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

    // [name, what it means, in the page's order]
    GROUPS: {
        ask: ['Need you', 'Say what each one was for. One you leave goes to the bank page without a category.'],
        post: ['Will be entered', 'With the category shown.'],
        list: ['Bank page only', 'These go to the bank page without a category. You can finish them there later.'],
        there: ['Already there', 'These are in your books or on the bank page. They are not entered twice.'],
    },
    BY: { rule: 'Your rule chose this category.', history: 'You used this category for them before.', person: 'You chose this.' },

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
        const start = s.bank_account_id ? '#ed-st-lines [data-group="ask"] .ed-line' : '#ed-st-account';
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
        const checks = s.checks || i.checks;
        Object.assign(i, { content_hash: s.content_hash || i.content_hash,
            checks: s.bank_account_id ? checks : [...checks, { level: 'stop', code: 'which_account', text: 'Say first which of your accounts this statement is for.' }] });
        EditionInbox._item = i;
        EditionStatements._s = s;
    },

    _line(n) { return EditionStatements._s.lines.find(l => l.n === n); },
    _group(l) { return EditionStatements.GROUPS[l.fate] ? l.fate : 'ask'; },
    _name(list, id) { const f = EditionStatements._lists[list].find(([v]) => v === id); return f ? f[1] : ''; },
    _day(iso) { return iso ? new Date(`${iso}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) : ''; },
    _may() { return EditionInbox._open(EditionInbox._item) && !App.isLocked(); },

    // ------------------------------------------------------- what is drawn

    _html() {
        const i = EditionInbox._item;
        const s = EditionStatements._s;
        const groups = Object.keys(EditionStatements.GROUPS).map(EditionStatements._groupHtml).join('');
        const checks = EditionInbox._checksHtml(s.checks || []);
        return `${EditionInbox._lastHtml()}<div id="ed-st-top">${EditionStatements._topHtml()}</div>
            ${checks ? `<section class="ed-part"><h3>What was checked</h3>${checks}</section>` : ''}
            <p id="ed-st-said" class="ed-note note--plain ed-st-said" role="status" hidden></p>
            <div id="ed-st-lines">${groups}</div>
            ${EditionStatements._may() ? `<details class="ed-part"><summary>A line is missing here</summary>${EditionStatements._newHtml()}</details>` : ''}
            <p class="ed-part">${EditionInbox._from(i)}</p>${EditionInbox._endHtml(i)}`;
    },

    _topHtml() {
        const i = EditionInbox._item;
        const s = EditionStatements._s;
        const open = EditionStatements._may();
        const count = g => s.lines.filter(l => EditionStatements._group(l) === g).length;
        const lines = n => `${n} ${n === 1 ? 'line' : 'lines'}`;
        const sum = sign => s.lines.reduce((t, l) => t + (Math.sign(Number(l.amount)) === sign ? EditionInbox._units(l.amount) : 0), 0) / 10000;
        const stop = (s.checks || []).some(c => c.level === 'stop');
        const said = !open ? EditionInbox._stateHtml(i)
            : !s.bank_account_id ? '<p class="note--caution ed-note">Say first which of your accounts this statement is for.</p>'
                : `<p class="${stop ? 'note--alert' : count('ask') ? 'note--caution' : 'note--ok'} ed-note"><strong>${lines(s.lines.length)}: ${count('post')} will be entered, ${count('ask')} need you${count('there') ? `, ${count('there')} already there` : ''}.</strong>${stop ? ' Something does not add up. Look at what was checked.' : ''}</p>`;
        const dates = s.start && s.end ? `${formatDate(s.start)} to ${formatDate(s.end)}` : s.end ? `Up to ${formatDate(s.end)}` : '';
        const money = v => (v === null || v === undefined ? 'not printed' : formatCurrency(v));
        return `${said}${!open && i.state === 'applied' && s.bank_account_id ? `<p class="ed-links"><a href="#/banking/${Number(s.bank_account_id)}">Open the bank page</a></p>` : ''}
            <div class="form-group ed-part"><label for="ed-st-account">Account</label><select id="ed-st-account" data-no-search${open ? '' : ' disabled'} onchange="EditionStatements.account(this)">
                ${s.bank_account_id ? '' : '<option value="">Choose the account...</option>'}${(s.accounts || []).map(a => `<option value="${Number(a.id)}"${a.id === s.bank_account_id ? ' selected' : ''}>${escapeHtml(a.name)}${a.last4 ? ` (ends in ${escapeHtml(a.last4)})` : ''}</option>`).join('')}</select>
                ${s.last4 ? `<span class="ed-meta">The statement is for an account ending in ${escapeHtml(s.last4)}.</span>` : ''}</div>
            <p class="ed-part">${dates ? `${dates}. ` : ''}${s.card ? 'Owed at the start' : 'Opening'} ${money(s.opening)}, in ${formatCurrency(sum(1))}, out ${formatCurrency(sum(-1))}, ${s.card ? 'owed at the end' : 'closing'} ${money(s.closing)}.</p>`;
    },

    _groupHtml(key) {
        const lines = EditionStatements._s.lines.filter(l => EditionStatements._group(l) === key);
        if (!lines.length) return '';
        const [name, means] = EditionStatements.GROUPS[key];
        const shut = key === 'there' && !lines.some(l => l.n === EditionStatements._open);
        return `<details class="ed-part ed-st-group" data-group="${key}"${shut ? '' : ' open'}><summary>${name} (${lines.length})</summary>
            <p class="ed-lead">${EditionStatements._may() ? means : ''}</p>
            <ul class="ed-lines">${lines.map(EditionStatements._lineHtml).join('')}</ul></details>`;
    },

    // A line is one button; what can be done with it is drawn when it is
    // opened. 300 lists of accounts would be slow, and nobody reads them.
    _lineHtml(l) {
        const open = l.n === EditionStatements._open;
        const category = l.account_id ? escapeHtml(EditionStatements._name('accounts', l.account_id)) : '';
        const why = l.error || (['ask', 'there'].includes(EditionStatements._group(l)) ? l.why : '');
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
        const was = l.printed && ['date', 'amount', 'payee'].some(k => l.printed[k] && String(l.printed[k]) !== String(l[k]))
            ? `<p class="ed-why">You changed this line. The page says: ${[l.printed.date && EditionStatements._day(l.printed.date), l.printed.payee && escapeHtml(l.printed.payee), l.printed.amount && formatCurrency(l.printed.amount)].filter(Boolean).join(', ')}.</p>` : '';
        if (!EditionStatements._may()) return `<div class="ed-line__edit">${words}${was}</div>`;
        const idea = !l.account_id && l.idea_account_id && EditionStatements._name('accounts', l.idea_account_id);
        const pick = group === 'there' ? '' : `<div class="form-group"><label for="ed-st-category">${Number(l.amount) < 0 ? 'What was it for?' : 'Where did it come from?'}</label>
                ${EditionStatements._selectHtml('ed-st-category', 'accounts', l.account_id, 'Choose a category...')}
                ${l.by && l.account_id ? `<span class="ed-meta">${EditionStatements.BY[l.by] || ''}</span>` : ''}</div>
            ${idea ? `<p>The AI's idea: <strong>${escapeHtml(idea)}</strong> ${act('Use it', `choose(${Number(l.idea_account_id)})`)}</p>` : ''}`;
        const same = l.same ? `<p>${escapeHtml(l.same.text)}${/^#\//.test(l.same.hash || '') ? ` <a href="${escapeHtml(l.same.hash)}">Open it</a>` : ''}</p>
            ${act('Yes, it is the same', "decide('same')")} ${act('No, a different one', "decide('new')")}` : group === 'there' ? act('It is a different one, enter it', "decide('new')") : '';
        const always = l.by === 'person' && l.account_id && l.may_always !== false ? act('Always do this?', `always(${Number(l.n)})`) : '';
        const correct = !EditionStatements._fix ? act('Correct this line', 'fix()') : `<div class="form-grid" data-amount-form>
                <div class="form-group"><label for="ed-st-date">Date</label><input type="date" id="ed-st-date" value="${escapeHtml(l.date || '')}"></div>
                <div class="form-group"><label for="ed-st-amount">Amount</label><input type="number" class="money" step="any" id="ed-st-amount" value="${escapeHtml(l.amount)}" aria-describedby="ed-st-amount-help"><span id="ed-st-amount-help" class="ed-meta">Money out has a minus.</span></div>
                <div class="form-group"><label for="ed-st-payee">Name</label><input type="text" id="ed-st-payee" value="${escapeHtml(l.payee || '')}"></div>
                <div class="form-group"><label for="ed-st-vendor">Vendor in your books</label>${EditionStatements._selectHtml('ed-st-vendor', 'vendors', l.vendor_id, 'None')}</div></div>
            ${act('Save the line', 'saveLine(this)')} ${act('This line is not on the page', 'remove()')}`;
        return `<div class="ed-line__edit" onkeydown="EditionStatements.keys(event)">${words}${was}${pick}${same}
            <div class="ed-line__do">${$('.ed-paper') && l.page ? '<button type="button" class="btn btn-sm btn-secondary ed-paper__fold" data-readonly-ok onclick="EditionPaper.show()">Show it on the page</button>' : ''} ${always} ${group === 'ask' || group === 'post' ? act('Bank page only', "decide('list')", 'title="Leave it on the bank page without a category" ') : ''} ${correct}</div></div>`;
    },

    _newHtml() {
        return `<p class="ed-lead">Add what is on the page and not in this list.</p><div class="form-grid" data-amount-form>
                <div class="form-group"><label for="ed-new-date">Date</label><input type="date" id="ed-new-date" value="${escapeHtml(EditionStatements._s.end || '')}"></div>
                <div class="form-group"><label for="ed-new-amount">Amount</label><input type="number" class="money" step="any" id="ed-new-amount" aria-describedby="ed-new-amount-help"><span id="ed-new-amount-help" class="ed-meta">Money out has a minus.</span></div>
                <div class="form-group"><label for="ed-new-payee">Name</label><input type="text" id="ed-new-payee"></div></div>
            <button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionStatements.add(this)">Add the line</button>`;
    },

    // ------------------------------------------------------- one line open

    _point(n) {
        const l = EditionStatements._line(n);
        const page = l && l.page && EditionPaper._doc && (EditionPaper._doc.pages || [])[l.page - 1];
        if (!page || !$('#ed-paper-view') || l.y === null || l.y === undefined) return;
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

    _inView(el) {
        const li = el.closest('[data-line]');
        if (li) li.scrollIntoView({ block: 'nearest' });
    },

    toggle(n) {
        const open = EditionStatements._open === n;
        EditionStatements._open = open ? null : n;
        EditionStatements._fix = false;
        EditionStatements._point(n);
        const may = EditionStatements._may() && EditionStatements._group(EditionStatements._line(n)) !== 'there';
        EditionStatements._drawLines(!open && may ? '#ed-st-category' : `[data-line="${n}"] .ed-line`);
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
        if (!account) return EditionStatements.decide('list');
        return EditionStatements._change([{ n, account_id: account }], n);
    },

    decide(decision) { return EditionStatements._change([{ n: EditionStatements._open, decision }]); },

    saveLine() {
        const l = EditionStatements._line(EditionStatements._open);
        const now = { date: $('#ed-st-date').value, amount: $('#ed-st-amount').value, payee: $('#ed-st-payee').value.trim(), vendor_id: Number($('#ed-st-vendor').value) || null };
        const change = Object.fromEntries(Object.entries(now).filter(([k, v]) => (k === 'amount' ? Number(v) !== Number(l[k]) : v !== (l[k] ?? (k === 'vendor_id' ? null : '')))));
        if (now.amount === '' || !now.date) { toast('A line needs a date and an amount.', 'error'); return null; }
        if (!Object.keys(change).length) { EditionStatements._fix = false; EditionStatements._drawLines('#ed-st-category'); return null; }
        return EditionStatements._change([{ n: l.n, ...change }], null, `[data-line="${l.n}"] .ed-line`);
    },

    remove() {
        const l = EditionStatements._line(EditionStatements._open);
        if (!confirm(`Take ${l.payee || 'this line'}, ${formatCurrency(l.amount)}, out of this list?`)) return null;
        return EditionStatements._change([], null, '#ed-st-lines summary', { remove: [l.n] });
    },

    add() {
        const [date, amount, payee] = ['date', 'amount', 'payee'].map(k => $(`#ed-new-${k}`).value.trim());
        if (!date || !Number(amount) || !payee) { toast('Fill in the date, the amount and the name.', 'error'); return null; }
        return EditionStatements._change([], null, '#ed-st-lines summary', { add: [{ date, amount, payee, page: EditionPaper._doc ? EditionPaper._n : 1 }] });
    },

    account(select) {
        const id = Number(select.value);
        if (!id) return null;
        return EditionStatements._send('account', { bank_account_id: id }, '#ed-st-account', true);
    },

    // `chosen`: the line a category was chosen for, to offer "always"
    async _change(changes, chosen = null, to = null, more = {}) {
        const { content_hash: seen } = EditionInbox._item;
        await EditionStatements._send('lines', { content_hash: seen, changes, ...more }, to, !!(more.add || more.remove), chosen);
    },

    async _send(what, body, to, all, chosen = null) {
        const i = EditionInbox._item;
        if (EditionInbox._busy) return;
        EditionInbox._busy = true;
        try {
            await API.post(`/edition/statements/${encodeURIComponent(i.ref)}/${what}`, body, { readOnly: true });
            EditionInbox._stale = true;
        } catch (err) { toast(err.message, 'error'); }
        // as it is now, whatever came of it: a refusal too can mean that it changed
        try { EditionStatements._take(i, await API.get(`/edition/statements/${encodeURIComponent(i.ref)}`)); } catch (err) { toast(err.message, 'error'); }
        EditionInbox._busy = false;
        if (!$('#ed-item') || EditionInbox._item !== i) return;
        EditionStatements._offer = chosen;
        if (all) {
            EditionStatements._open = null;
            EditionStatements._fix = false;
            $('#ed-item').innerHTML = EditionStatements._html();
            SaveKeys.label($('#modal-body'));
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
        $('#ed-st-top').innerHTML = EditionStatements._topHtml();
        $('.ed-actions').innerHTML = EditionInbox._actionsHtml(EditionInbox._item);
        SaveKeys.label($('#modal-body'));
        EditionStatements._sayChosen();
        EditionInbox._shownAt = Date.now();
        EditionStatements._drawLines(to || (next ? '#ed-st-category' : '.ed-actions [type="submit"]'));
        if (next) EditionStatements._point(next.n);
    },

    _sayChosen() {
        const line = $('#ed-st-said');
        const l = EditionStatements._offer && EditionStatements._line(EditionStatements._offer);
        line.hidden = !l || !l.account_id;
        if (line.hidden) return;
        line.innerHTML = `${escapeHtml(l.payee || 'This line')}: ${escapeHtml(EditionStatements._name('accounts', l.account_id))}.
            ${l.may_always === false ? '' : `<button type="button" class="btn btn-sm btn-secondary" data-write onclick="EditionStatements.always(${Number(l.n)})">Always do this?</button>`}`;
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
            $('#ed-st-top').innerHTML = EditionStatements._topHtml();
            EditionStatements._drawLines(EditionStatements._open ? '#ed-st-category' : '.ed-actions [type="submit"]');
            line.hidden = false;
            line.textContent = r.sentence || (r.rule ? 'From now on this is done every time.' : 'This cannot be made a rule.');
        } catch (err) { toast(err.message, 'error'); }
    },

    // The yes. The dialog stays and says what came of it: a line may have
    // been refused, and the others entered.
    async submit(e) {
        e.preventDefault();
        const i = EditionInbox._item;
        if (Date.now() - EditionInbox._shownAt < EditionInbox.TOO_SOON) return;
        const button = e.target.querySelector('[type="submit"]');
        await EditionInbox._doing(button, async () => {
            const said = await API.post(`/edition/proposals/${encodeURIComponent(i.ref)}/approve`, { content_hash: i.content_hash, password: null });
            EditionInbox._stale = true;
            if (said.state !== 'applied') toast(said.reason || 'It did not go through.', 'error');
            else toastPosted(`Done: ${i.title}`);
            await EditionInbox.view(i.ref);
            App.dialogAddressed();
        });
    },
};
