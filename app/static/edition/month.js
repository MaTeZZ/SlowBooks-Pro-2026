/* Month end: the month in half a page, what is left to do, what is worth a
   second look, and the sign-off. Every figure and sentence is the server's
   (app/edition/month). Nothing here changes the books. */

const EditionMonth = {
    _month: null,
    _data: null,
    _papers: null,    // payments and bills without a receipt
    _unusual: null,
    _check: null,     // whether the books agree with themselves
    _busy: false,

    read: month => API.get(`/edition/month/${encodeURIComponent(month)}`),
    // each address whole: a test looks for a caller of every route
    _get: {
        _papers: () => API.get(`/edition/month/${EditionMonth._month}/papers`),
        _unusual: () => API.get(`/edition/month/${EditionMonth._month}/unusual`),
        _check: () => API.get(`/edition/month/${EditionMonth._month}/books-check`),
    },

    // The last month that is over.
    last(today = new Date()) {
        const day = new Date(today.getFullYear(), today.getMonth() - 1, 1);
        return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}`;
    },

    // ------------------------------------------------------------ the page

    async render(query) {
        EditionMonth._month = /^\d{4}-\d{2}$/.test((query && query.month) || '') ? query.month : EditionMonth.last();
        EditionMonth._papers = EditionMonth._unusual = EditionMonth._check = null;
        const d = EditionMonth._data = await EditionMonth.read(EditionMonth._month);
        return `<div class="page-header page-header--filters"><h2>Month end</h2>
                <div class="btn-group ed-tools"><label class="ed-switch">Month <select id="mo-month" data-no-search data-readonly-ok onchange="App.navigate('#/month-end?month=' + this.value)">${EditionMonth._monthsHtml(d)}</select></label></div></div>
            <div id="mo" class="mo">
                <div id="mo-top">${EditionMonth._topHtml()}</div>
                ${d.weeks ? `<p class="note--plain ed-note">${escapeHtml(d.weeks)}</p>` : ''}
                <section id="mo-look" aria-labelledby="mo-h-look">${EditionMonth._lookHtml()}</section>
                <section id="mo-left" aria-labelledby="mo-h-left">${EditionMonth._leftHtml()}</section>
                <section id="mo-odd" aria-labelledby="mo-h-odd">${EditionMonth._oddHtml()}</section>
                <section id="mo-sign" aria-labelledby="mo-h-sign">${EditionMonth._signHtml()}</section>
                <div id="mo-line">${EditionMonth._lineHtml()}</div>
            </div>`;
    },

    // Somebody who comes for the figures reads first that they are others now.
    _topHtml() {
        const { signoff, name } = EditionMonth._data;
        return signoff.state === 'changed' ? `<p class="note--caution ed-note">${escapeHtml(name)} changed after it was signed off. <button type="button" class="tx-plain" data-readonly-ok onclick="EditionMonth.toChanged()">See what changed</button></p>` : '';
    },

    toChanged() {
        if ($('#mo-changed')) $('#mo-changed').open = true;
        $('#mo-sign').scrollIntoView({ block: 'start' });
        EditionMonth._focus($('#mo-h-sign'));
    },

    _monthsHtml(d) {
        const known = d.months.some(x => x.month === d.month) ? d.months : [...d.months, { month: d.month, label: d.label }];
        return known.map(x => `<option value="${escapeHtml(x.month)}"${x.month === d.month ? ' selected' : ''}>${escapeHtml(x.label)}</option>`).join('');
    },

    // The rest fills itself in, the slowest last. On paper only the first
    // block is printed, for as long as this page is the one on the screen.
    mount() {
        document.body.classList.add('prints-month');
        EditionMonth._fill();
        return () => document.body.classList.remove('prints-month');
    },

    async _fill() {
        const month = EditionMonth._month;
        const here = () => $('#mo') && EditionMonth._month === month;
        const get = async name => {
            let found;
            try { found = await EditionMonth._get[name](); } catch (err) { found = { error: err.message }; }
            if (here()) EditionMonth[name] = found;
            return here();
        };
        const lists = await Promise.all([get('_papers'), get('_unusual')]);
        if (lists.every(Boolean)) EditionMonth._draw('odd');
        if (here() && await get('_check')) EditionMonth._drawCheck();
    },

    // Sentences come with the app's own words; a company may have others.
    _words(text) { return escapeHtml(Terms.text(text || '')); },
    _s(n, one, many) { return n === 1 ? one : `${n} ${many}`; },
    _when(iso) { return iso ? new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) : ''; },

    // ------------------------------------------------- the month in short

    _lookHtml() {
        const { look, label } = EditionMonth._data;
        const part = p => (typeof p === 'string' ? EditionMonth._words(p) : `<a href="${escapeHtml(p.hash)}">${formatCurrency(p.value)}</a>`);
        return `<div class="mo-head"><h3 id="mo-h-look">${escapeHtml(label)}</h3>
                <button type="button" class="btn btn-sm btn-secondary" data-readonly-ok onclick="window.print()">Print</button></div>
            ${(App.settings || {}).company_name ? `<p class="mo-paper">${escapeHtml(App.settings.company_name)}</p>` : ''}
            ${look.parts.map(parts => `<p>${parts.map(part).join('')}</p>`).join('')}
            ${Object.keys(look.figures).length ? `<p class="ed-meta">${escapeHtml(look.basis)}</p>` : ''}`;
    },

    // ------------------------------------------------------ what is left

    _leftHtml() {
        const { items, over, name } = EditionMonth._data;
        const of = state => items.filter(i => i.state === state);
        const left = of('left');
        const fold = (title, list, row) => (list.length ? `<details class="tx-fold"><summary>${title} (${list.length})</summary><ul class="ed-cards">${list.map(row).join('')}</ul></details>` : '');
        const quiet = i => `<li class="ed-card" data-key="${escapeHtml(i.key)}"><div class="ed-card__what"><strong>${escapeHtml(i.title)}</strong> ${EditionMonth._words(i.text)}${i.always ? '<div class="ed-meta">A statement that ends within the month is enough, every month.</div>' : ''}</div>
            ${i.go ? `<div class="ed-card__do">${i.always ? `<button type="button" class="btn btn-secondary" data-write aria-label="Not enough any more: ${escapeHtml(i.title)}" onclick="EditionMonth.takeBack(this, true)">Not enough any more</button>` : ''}${EditionMonth._goHtml(i)}</div>` : ''}</li>`;
        const info = of('info');
        return `<h3 id="mo-h-left">What is left</h3>
            ${left.length ? `<ul class="ed-cards">${left.map(EditionMonth._itemHtml).join('')}</ul>`
                : `<p class="tx-ok">${items.some(i => i.state !== 'info') ? `Nothing is left to do for ${escapeHtml(name)}${over ? '' : ' so far'}.` : `We found nothing to do for ${escapeHtml(name)}.`}</p>`}
            ${fold('Fine as it is', of('fine'), EditionMonth._fineHtml)}
            ${fold('Done', of('done'), quiet)}
            ${info.length ? `<ul class="ed-cards mo-info">${info.map(quiet).join('')}</ul>` : ''}
            <p id="mo-check" class="ed-meta" role="status">${EditionMonth._checkHtml()}</p>`;
    },

    _goHtml(i) {
        const label = `aria-label="${escapeHtml(`Go: ${i.title}`)}"`;
        if (i.key === 'receipts') return `<button type="button" class="btn btn-primary" data-readonly-ok ${label} onclick="EditionMonth.toPapers()">Go</button>`;
        return i.go ? `<a class="btn btn-${i.state === 'left' ? 'primary' : 'secondary'}" href="${escapeHtml(i.go.hash)}" ${label}>${escapeHtml(i.go.text)}</a>` : '';
    },

    _itemHtml(i) {
        return `<li class="ed-card ed-card--look" data-key="${escapeHtml(i.key)}" data-seen="${escapeHtml(i.seen)}"><div class="ed-card__what"><span class="ed-title">${escapeHtml(i.title)}</span>
                <div>${EditionMonth._words(i.text)}</div></div>
            <div class="ed-card__do"><button type="button" class="btn btn-secondary" data-write aria-label="Fine as it is: ${escapeHtml(i.title)}" onclick="EditionMonth.why(this)">Fine as it is</button>${EditionMonth._goHtml(i)}</div></li>`;
    },

    _fineHtml(i) {
        const who = `${escapeHtml(i.by || '')}, ${EditionMonth._when(i.at)}${i.note ? `: “${escapeHtml(i.note)}”` : ''}`;
        return `<li class="ed-card" data-key="${escapeHtml(i.key)}"><div class="ed-card__what"><strong>${escapeHtml(i.title)}</strong> ${EditionMonth._words(i.text)}<div class="ed-meta">Fine as it is, said ${who}</div></div>
            <div class="ed-card__do"><button type="button" class="btn btn-secondary" data-write aria-label="Not fine after all: ${escapeHtml(i.title)}" onclick="EditionMonth.takeBack(this)">Not fine after all</button></div></li>`;
    },

    // "Fine as it is" asks for a reason, and takes none for an answer.
    why(button) {
        const card = button.closest('[data-key]');
        const { key } = card.dataset;
        const bank = key.startsWith('bank:');
        card.querySelector('.ed-card__do').hidden = true;
        card.insertAdjacentHTML('beforeend', `<form class="mo-why" data-enter-submits onsubmit="EditionMonth.fine(event)">
            <div class="form-group"><label for="mo-note">Why? (You can leave this empty.)</label><input type="text" id="mo-note" maxlength="300" autocomplete="off" data-write></div>
            ${bank ? '<label class="ed-mode"><input type="checkbox" id="mo-within" data-write> Its statements never end on the last day. One that ends within the month is enough, every month.</label>' : ''}
            <div class="tx-q__do"><button type="submit" class="btn btn-primary" data-write>Fine as it is</button><button type="button" class="btn btn-secondary" onclick="EditionMonth.leave(this)">Cancel</button></div></form>`);
        EditionMonth._focus(card.querySelector('#mo-note'));
    },

    leave(button) {
        const card = button.closest('[data-key]');
        card.querySelector('form').remove();
        card.querySelector('.ed-card__do').hidden = false;
        EditionMonth._focus(card.querySelector('.ed-card__do button'));
    },

    fine(e) {
        e.preventDefault();
        const card = e.target.closest('[data-key]');
        const { key, seen } = card.dataset;
        const note = card.querySelector('#mo-note').value.trim() || null;
        const within = card.querySelector('#mo-within');
        const always = !!within && within.checked;
        return EditionMonth._doing(e.target.querySelector('[type="submit"]'), async () => {
            await EditionMonth._mark({ item: key, state: 'fine', note, always, ...(always ? {} : { seen }) });
            await EditionMonth._again('#mo-h-left');
        });
    },

    takeBack(button, always = false) {
        const { key } = button.closest('[data-key]').dataset;
        return EditionMonth._doing(button, async () => {
            await EditionMonth._mark({ item: key, state: null, always });
            await EditionMonth._again('#mo-h-left');
        });
    },

    _checkHtml() {
        const c = EditionMonth._check;
        const { month, over } = EditionMonth._data;
        if (!c) return 'Looking whether the books agree with themselves…';
        if (c.error) return `We could not look whether the books agree with themselves. ${escapeHtml(c.error)}`;
        const on = new Date(Number(month.slice(0, 4)), Number(month.slice(5)), 0).getDate();
        return `${c.differences ? '<strong class="ed-why">Your books do not agree with themselves.</strong> ' : ''}${escapeHtml(c.sentence)} <a href="#/reports/books-check${over ? `?as_of_date=${month}-${on}` : ''}">Books Check</a>`;
    },

    _drawCheck() { if ($('#mo-check')) $('#mo-check').innerHTML = EditionMonth._checkHtml(); },

    toPapers() {
        const to = $('#mo-h-papers') || $('#mo-h-odd');
        to.scrollIntoView({ block: 'start' });
        EditionMonth._focus(to);
    },

    // ------------------------------------------------------ look at these

    _oddHtml() {
        const { _unusual: odd, _papers: papers } = EditionMonth;
        if (!odd || !papers) return '<h3 id="mo-h-odd">Look at these</h3><p class="ed-meta" role="status">Looking…</p>';
        const over = `${EditionMonth._data.over ? '' : ' so far'}.`;
        return `<h3 id="mo-h-odd">Look at these</h3>
            ${odd.error ? `<p class="ed-why">${escapeHtml(odd.error)}</p>` : odd.rows.length ? `<ul class="ed-cards">${odd.rows.map(EditionMonth._rowHtml).join('')}</ul>${odd.more ? `<p class="ed-meta">${EditionMonth._s(odd.more, 'One more comes', 'more come')} up when you are done with these.</p>` : ''}`
                : `<p class="ed-lead">We saw nothing unusual${over}</p>`}
            ${EditionMonth._neverHtml(odd.over, 'Over, not missed any more')}
            <h4 id="mo-h-papers">Without a receipt</h4>
            ${papers.error ? `<p class="ed-why">${escapeHtml(papers.error)}</p>` : EditionMonth._papersHtml(papers)}`;
    },

    _rowHtml(r) {
        const text = escapeHtml(r.text);
        return `<li class="ed-card" data-key="${escapeHtml(r.key)}" data-seen="${escapeHtml(r.amount)}" data-payee="${escapeHtml(r.payee || '')}"><div class="ed-card__what">${EditionMonth._words(r.text)}</div>
            <div class="ed-card__do">${r.always ? `<button type="button" class="btn btn-secondary" data-write aria-label="That is over: ${text}" onclick="EditionMonth.gone(this)">That is over</button>` : ''}
                <button type="button" class="btn btn-secondary" data-write aria-label="This is right: ${text}" onclick="EditionMonth.right(this)">This is right</button>
                <a class="btn btn-secondary" href="${escapeHtml(r.hash)}" aria-label="Open: ${text}">Open</a></div></li>`;
    },

    SHOWN: 5,

    _papersHtml(p) {
        const few = p.rows.slice(0, EditionMonth.SHOWN);
        const rest = p.rows.slice(EditionMonth.SHOWN);
        const list = rows => `<ul class="ed-cards">${rows.map(EditionMonth._paperHtml).join('')}</ul>`;
        return `<div id="mo-from" class="ed-lead">From ${formatCurrency(p.from)} up. <button type="button" class="tx-plain" data-write onclick="EditionMonth.askFrom()">Change</button></div>
            ${p.rows.length ? list(few) : '<p class="tx-ok">Every payment and bill has one.</p>'}
            ${rest.length ? `<details class="tx-fold"><summary>Show ${rest.length} more</summary>${list(rest)}</details>` : ''}
            ${p.more ? `<p class="ed-meta">${EditionMonth._s(p.more, 'One smaller one', 'smaller ones')} not shown.</p>` : ''}
            ${EditionMonth._neverHtml(p.never, 'No receipt needed for')}`;
    },

    _paperHtml(r) {
        const what = escapeHtml(`${r.payee || 'No name'}, ${formatCurrency(r.amount)}`);
        return `<li class="ed-card" data-key="${escapeHtml(r.key)}" data-payee="${escapeHtml(r.payee)}" data-payee-key="${escapeHtml(r.payee_key || '')}"><div class="ed-card__what"><strong>${escapeHtml(r.payee || 'No name')}</strong> ${formatCurrency(r.amount)}
                <div class="ed-meta">${formatDate(r.date)}${r.account ? `, ${escapeHtml(r.account)}` : ''}</div></div>
            <div class="ed-card__do">${r.payee_key ? `<button type="button" class="btn btn-secondary" data-write aria-label="Never for this payee: ${what}" onclick="EditionMonth.never(this)">Never for this payee</button>` : ''}
                <button type="button" class="btn btn-secondary" data-write aria-label="None needed: ${what}" onclick="EditionMonth.none(this)">None needed</button>
                <a class="btn btn-secondary" href="${escapeHtml(r.hash)}" aria-label="Open: ${what}">Open</a></div></li>`;
    },

    // What was said for good can be taken back.
    _neverHtml(list, title) {
        if (!list || !list.length) return '';
        return `<details class="tx-fold"><summary>${title} (${list.length})</summary><ul class="ed-cards">${list.map(r => `<li class="ed-card" data-key="${escapeHtml(r.key)}"><div class="ed-card__what">${escapeHtml(r.name)}</div>
            <div class="ed-card__do"><button type="button" class="btn btn-secondary" data-write aria-label="Ask again: ${escapeHtml(r.name)}" onclick="EditionMonth.askAgain(this)">Ask again</button></div></li>`).join('')}</ul></details>`;
    },

    // One press each, and a way back.
    _say(button, body, back, done) {
        const card = button.closest('[data-key]');
        const next = card.nextElementSibling || card.previousElementSibling;
        const to = next ? `#mo-odd [data-key="${next.dataset.key}"] button` : '#mo-h-odd';
        return EditionMonth._doing(button, async () => {
            await EditionMonth._mark(body);
            await EditionMonth._lists(to);
            toastAction(done, 'Undo', () => EditionMonth._doing(null, async () => {
                await EditionMonth._mark(back);
                await EditionMonth._lists();
            }));
        });
    },
    right(button) {
        const { key, seen } = button.closest('[data-key]').dataset;
        return EditionMonth._say(button, { item: key, state: 'fine', seen }, { item: key, state: null }, 'Not shown any more for this month.');
    },
    none(button) {
        const { key } = button.closest('[data-key]').dataset;
        return EditionMonth._say(button, { item: key, state: 'none' }, { item: key, state: null }, 'No receipt is needed for this one.');
    },
    gone(button) {
        const { key, payee } = button.closest('[data-key]').dataset;
        return EditionMonth._say(button, { item: key, state: 'gone', always: true, note: payee }, { item: key, state: null, always: true }, `${payee} is not missed any more.`);
    },
    never(button) {
        const { payeeKey, payee } = button.closest('[data-key]').dataset;
        const item = `payee:${payeeKey}`;
        return EditionMonth._say(button, { item, state: 'none', always: true, note: payee }, { item, state: null, always: true }, `We never ask for a receipt of ${payee} again.`);
    },
    askAgain(button) {
        const { key } = button.closest('[data-key]').dataset;
        return EditionMonth._doing(button, async () => {
            await EditionMonth._mark({ item: key, state: null, always: true });
            await EditionMonth._lists('#mo-h-odd');
        });
    },

    askFrom() {
        $('#mo-from').innerHTML = `<form class="mo-from" data-enter-submits onsubmit="EditionMonth.setFrom(event)"><div class="form-group"><label for="mo-limit">Ask for a receipt from</label>
            <input type="number" class="money" step="any" id="mo-limit" value="${escapeHtml(EditionMonth._papers.from)}" data-write></div><button type="submit" class="btn btn-primary" data-write>Save</button></form>`;
        EditionMonth._focus($('#mo-limit'));
    },

    setFrom(e) {
        e.preventDefault();
        const typed = $('#mo-limit').value.trim();
        if (typed === '' || Number(typed) < 0) { toast('Type an amount, 0 or more.', 'error'); return null; }
        return EditionMonth._doing(e.target.querySelector('button'), async () => {
            await API.put('/edition/month/settings', { receipt_from: typed }, { readOnly: true });
            await EditionMonth._lists('#mo-from button');
        });
    },

    // ------------------------------------------------------- the sign-off

    _signHtml() {
        const { signoff: s, items, over, name } = EditionMonth._data;
        const left = items.filter(i => i.state === 'left').length;
        const month = escapeHtml(name);
        const title = '<h3 id="mo-h-sign">Sign-off</h3>';
        const note = s.note ? `<p>${escapeHtml(s.by)} wrote: “${escapeHtml(s.note)}”</p>` : '';
        const then = s.open.length ? `<p class="ed-meta">Left open then: ${s.open.map(escapeHtml).join(', ')}.</p>` : '';
        if (s.state === 'signed') return `${title}<p class="tx-ok">${escapeHtml(s.sentence)}</p>${note}${then}${EditionMonth._afterHtml()}`;
        const changed = s.state === 'changed' ? `<p class="note--caution ed-note">${EditionMonth._words(s.sentence)}</p>${EditionMonth._changedHtml(s.changed)}${note}${then}` : '';
        if (!over) return `${title}${changed}<p>${month} is not over yet. You can sign it off when it is.</p>`;
        if (!s.may) return `${title}${changed || `<p>${month} is not signed off.</p>`}<p class="ed-meta">An administrator or a bookkeeper signs off a month.</p>`;
        return `${title}${changed}
            <p>You say that ${month} is complete, as far as you know. Signing off changes nothing in your books and locks nothing. If a figure of ${month} changes afterwards, your Inbox tells you.</p>
            <form class="mo-signing" onsubmit="EditionMonth.sign(event)">
                <div class="form-group"><label for="mo-sign-note">${left ? `${left === 1 ? 'One thing is' : `${left} things are`} left. Why do you sign off anyway?` : 'A note, if you like'}</label><textarea id="mo-sign-note" rows="2" maxlength="1000" data-write${left ? ' required' : ''}></textarea></div>
                <button type="submit" class="btn btn-primary" data-write>${s.state === 'changed' ? 'Sign off again' : `Sign off ${month}`}</button></form>`;
    },

    _changedHtml(c) {
        const row = a => `<li>${EditionMonth._words(a.name)}${a.before === null ? ' changed' : `: ${formatCurrency(a.before)}, now ${formatCurrency(a.now)}`}</li>`;
        const entry = e => `<li>${e.hash ? `<a href="${escapeHtml(e.hash)}">${EditionMonth._words(e.text)}</a>` : EditionMonth._words(e.text)}</li>`;
        if (!c.accounts.length) return '';
        return `<details class="tx-fold" id="mo-changed"><summary>What changed</summary><ul class="tx-list">${c.accounts.map(row).join('')}</ul>${c.entries.length ? `<p>By:</p><ul class="tx-list">${c.entries.map(entry).join('')}</ul>` : ''}</details>`;
    },

    _afterHtml() {
        const { month } = EditionMonth._data;
        const last = `${month}-${new Date(Number(month.slice(0, 4)), Number(month.slice(5)), 0).getDate()}`;
        return `<ul class="ed-cards mo-after"><li class="ed-card"><div class="ed-card__what">Give your accountant the month: one file with the statements, the ledger and the changes.</div>
                <div class="ed-card__do"><a class="btn btn-secondary" href="#/reports/accountants-package?start_date=${month}-01&amp;end_date=${last}" aria-label="Open the file for your accountant">Open</a></div></li>
            ${App.isAdmin() ? `<li class="ed-card"><div class="ed-card__what">Lock the month: with ${formatDate(last)} as the closing date, nothing up to that day can be changed by accident.</div>
                <div class="ed-card__do"><a class="btn btn-secondary" href="#/settings" data-admin aria-label="Go to the closing date in Settings" onclick="EditionMonth.toClosing()">Go</a></div></li>` : ''}</ul>`;
    },

    toClosing() {
        try { sessionStorage.setItem('settings_focus', 'settings-closing-date'); } catch (e) { /* it opens at its top */ }
    },

    sign(e) {
        e.preventDefault();
        const { seen } = EditionMonth._data.signoff;
        const note = $('#mo-sign-note').value.trim() || null;
        return EditionMonth._doing(e.target.querySelector('button'), async () => {
            try {
                await API.post(`/edition/month/${EditionMonth._month}/sign`, { seen, note }, { readOnly: true });
            } catch (err) {
                if (err.status === 409) {  // shown as it is now, with what was typed
                    await EditionMonth._again('#mo-h-sign');
                    if ($('#mo-sign-note')) $('#mo-sign-note').value = note || '';
                }
                throw err;
            }
            toast(`${EditionMonth._data.name} is signed off.`);
            await EditionMonth._again('#mo-h-sign');
        });
    },

    // ------------------------------------------------------- in the Inbox

    // One line, without a figure.
    inboxHtml(value) {
        const lines = value.lines || [{ text: value.text }];
        return `<section class="ed-group" aria-labelledby="ed-h-month"><h3 id="ed-h-month">Month end</h3><ul class="ed-cards">${lines.map(r => `<li class="ed-card${r.changed ? ' ed-card--look' : ''}" data-month="${escapeHtml(r.month || '')}">
            <div class="ed-card__what"><a class="ed-title" href="#/month-end${r.month ? `?month=${escapeHtml(r.month)}` : ''}">${escapeHtml(r.text)}</a></div>
            <div class="ed-card__do">${r.changed ? '' : `<button type="button" class="btn btn-secondary" data-write aria-label="Not for me: ${escapeHtml(r.text)}" onclick="EditionMonth.notForMe(this)">Not for me</button>
                `}<a class="btn btn-primary" href="#/month-end${r.month ? `?month=${escapeHtml(r.month)}` : ''}" aria-label="Open Month end: ${escapeHtml(r.text)}">Open</a></div></li>`).join('')}</ul></section>`;
    },

    notForMe(button) {
        return EditionMonth._doing(button, async () => {
            await API.put('/edition/month/settings', { line: false }, { readOnly: true });
            toast('The Inbox does not remind you of month end any more. The page Month end can turn it on again.');
            await App.navigate(location.hash);
        });
    },

    _lineHtml() {
        return EditionMonth._data.line ? '' : `<p class="ed-meta">The Inbox does not remind you of month end. <button type="button" class="tx-plain" data-write onclick="EditionMonth.lineOn(this)">Remind me again</button></p>`;
    },

    lineOn(button) {
        return EditionMonth._doing(button, async () => {
            await API.put('/edition/month/settings', { line: true }, { readOnly: true });
            await EditionMonth._again('#mo-h-sign');
            toast('The Inbox tells you when a month is over.');
        });
    },

    // ------------------------------------------------------------ together

    _mark(body) { return API.put(`/edition/month/${EditionMonth._month}/marks`, body, { readOnly: true }); },

    // One thing at a time for this page; what goes wrong is said.
    async _doing(button, work) {
        if (EditionMonth._busy) return;
        EditionMonth._busy = true;
        try {
            if (button) await Edition.working(button, work);
            else await work();
        } catch (err) { toast(err.message, 'error'); } finally { EditionMonth._busy = false; }
    },

    _draw(part, to) {
        if (!$(`#mo-${part}`)) return;  // the person has moved on
        $(`#mo-${part}`).innerHTML = EditionMonth[`_${part}Html`]();
        if (to) EditionMonth._focus($(to));
    },

    // The list and the sign-off as they are now. What is typed in the note stays.
    async _again(to) {
        const month = EditionMonth._month;
        const data = await EditionMonth.read(month);
        if (EditionMonth._month !== month || !$('#mo')) return;
        EditionMonth._data = data;
        const note = $('#mo-sign-note') && $('#mo-sign-note').value;
        for (const part of ['top', 'look', 'left', 'sign', 'line']) EditionMonth._draw(part);
        if (note && $('#mo-sign-note')) $('#mo-sign-note').value = note;
        if (to) EditionMonth._focus($(to));
    },

    // The two lists, and the line about receipts with them.
    async _lists(to) {
        const month = EditionMonth._month;
        const [papers, odd] = await Promise.all([EditionMonth._get._papers(), EditionMonth._get._unusual()]);
        if (EditionMonth._month !== month || !$('#mo')) return;
        const open = [...$$('#mo-odd details[open] > summary')].map(s => s.textContent.replace(/\d+/, ''));
        Object.assign(EditionMonth, { _papers: papers, _unusual: odd });
        EditionMonth._draw('odd');
        for (const s of $$('#mo-odd details > summary')) if (open.includes(s.textContent.replace(/\d+/, ''))) s.parentElement.open = true;
        await EditionMonth._again();
        if (to) EditionMonth._focus($(to) || $('#mo-h-odd'));
    },

    // The keyboard goes on where the page was drawn again.
    _focus(el) {
        if (!el) return;
        if (!el.matches('a, button, input, select, textarea')) el.tabIndex = -1;
        focusFor(el, _byKeyboard());
    },
};

Edition.install('Month end', () => {
    App.routes['/month-end'] = { page: 'month-end', label: 'Month end', render: (_id, query) => EditionMonth.render(query), mount: () => EditionMonth.mount() };
    const at = FastRack.CATALOG.findIndex(c => c.id === 'reports') + 1;
    FastRack.CATALOG.splice(at, 0, { id: 'edition_month', label: 'Month end', kind: 'nav', target: '#/month-end', page: 'month-end' });
    $('#sidebar .nav-link[data-page="reports"]').closest('li').insertAdjacentHTML('afterend', `<li>
        <a href="#/month-end" class="nav-link" data-page="month-end"><span class="nav-icon" aria-hidden="true">&#9745;</span>
        Month end</a></li>`);
    EditionInbox.MORE.month = value => EditionMonth.inboxHtml(value);
});
