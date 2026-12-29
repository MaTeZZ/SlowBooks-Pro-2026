/* Payment reminders: one card in the Inbox while customers are late, and
   behind it a letter for each of them, open to be read and changed. Nothing
   goes out before the button that says how many. Who gets one, with which
   text, and what became of it, is the server's to say
   (app/edition/reminders.py). */
const EditionReminders = {
    AT: '#/payment-reminders',
    _now: null,           // the letters as the server has them
    _ticks: new Map(),    // invoice id -> what the person ticked or unticked
    _typed: new Map(),    // invoice id -> {subject, body} not saved yet
    _faults: new Map(),   // invoice id -> why its text could not be saved
    _saving: null,
    _said: '',            // what came of the last press, over the letters
    _kinder: null,        // the AI's texts, shown once
    _changed: false,      // the list under the dialog is out of date

    // Where a person turns on what stands in the way: [address, the section]
    TURN_ON: {
        feature: ['#/settings', 'settings-h-features'],
        auto: ['#/settings', 'settings-h-collections'],
        rules: ['#/settings', 'settings-h-reminder-rules'],
        email: ['#/settings', 'settings-h-email-smtp'],
        test: ['#/settings', 'settings-h-email-smtp'],
        theirs_paused: ['#/automatic-emails', ''],
    },

    // ------------------------------------------------- the card in the Inbox

    cardHtml(v) {
        const n = Number(v.count);
        const who = n === 1 ? `1 ${T('customer')} is late` : `${n} ${T('customers')} are late`;
        return `<section class="ed-group" aria-labelledby="ed-h-late"><h3 id="ed-h-late">Late ${T('customers')}</h3><ul class="ed-cards">
            <li class="ed-card ed-card--look" data-late data-ref="late">
                <div class="ed-card__what"><a class="ed-title" href="${EditionReminders.AT}">${who}: ${formatCurrency(v.amount)}</a>
                    <div>${n === 1 ? 'A reminder is written and waits for you.' : 'A reminder for each is written and waits for you.'}</div>
                    ${v.maybe_paid ? `<div class="ed-why">${n === 1 ? 'They may have paid already: look first.' : `${Number(v.maybe_paid)} of them may have paid already. Those are not ticked.`}</div>` : ''}
                    <div class="ed-meta">The oldest is ${EditionReminders._days(v.oldest)} late. Nothing is sent until you say so.</div></div>
                <div class="ed-card__do"><button type="button" class="btn btn-secondary" data-write aria-label="Not now: payment reminders" onclick="EditionReminders.notNow(this)">Not now</button>
                    <a class="btn btn-primary" href="${EditionReminders.AT}" aria-label="Look at the payment reminders">Look</a></div></li></ul></section>`;
    },

    notNow(button) {
        return Edition.working(button, async () => {
            const { until } = await API.post('/edition/reminders/not-now', null, { readOnly: true });
            toast(`Reminders are shown to you again on ${formatDate(until)}.`);
            await App.navigate(location.hash);
            EditionInbox.count();
        });
    },

    // --------------------------------- money that came in, and whose it is

    // Lines of the bank that fit an open invoice (app/edition/bank_money.py).
    // One press makes the payment as a card and opens it: the yes is there.
    moneyHtml(v) {
        const into = x => `${formatCurrency(x.amount)} came into ${escapeHtml(x.bank)} on ${formatDate(x.date)}`;
        const wrote = x => (x.words ? `<div class="ed-meta">The bank wrote: <q>${escapeHtml(x.words)}</q></div>` : '');
        const offer = x => `<li class="ed-card ed-card--look" data-money="${Number(x.line)}">
            <div class="ed-card__what"><span class="ed-title">A payment from ${escapeHtml(x.customer)}: ${formatCurrency(x.amount)}</span>
                <div>${into(x)}. ${escapeHtml(Terms.text(x.why))}</div>${wrote(x)}</div>
            <div class="ed-card__do"><a class="btn btn-secondary" href="${escapeHtml(x.hash)}" aria-label="Open the bank page for the payment from ${escapeHtml(x.customer)}">Bank page</a>
                <button type="button" class="btn btn-primary" data-write aria-label="Prepare the payment from ${escapeHtml(x.customer)}, ${formatCurrency(x.amount)}" onclick="EditionReminders.receive(this)">Prepare it</button></div></li>`;
        const ask = x => `<li class="ed-card ed-card--look" data-ask="${Number(x.line)}"><div class="ed-card__what"><span class="ed-title">Whose payment is this? ${formatCurrency(x.amount)}</span>
                <div>${into(x)}. ${escapeHtml(Terms.text(x.why))}</div>${wrote(x)}</div>
            <div class="ed-card__do"><a class="btn btn-primary" href="${escapeHtml(x.hash)}" aria-label="Look at ${formatCurrency(x.amount)} of ${formatDate(x.date)} on the bank page">Look</a></div></li>`;
        const { offers = [], asks = [], more = 0 } = v;
        return `<section class="ed-group" aria-labelledby="ed-h-money"><h3 id="ed-h-money">Money from ${T('customers')}</h3>
            ${offers.length ? '<p class="ed-lead">This money is on your bank page and not in your books yet. "Prepare it" makes the payment for you to read. Nothing is entered until you say yes.</p>' : ''}
            <ul class="ed-cards">${offers.map(offer).join('')}${asks.map(ask).join('')}</ul>
            ${more ? `<p class="ed-meta">${Number(more)} more like ${asks.length === 1 ? 'this' : 'these'} on <a href="#/banking">your bank page</a>.</p>` : ''}</section>`;
    },

    receive(button) {
        const line = Number(button.closest('[data-money]').dataset.money);
        return Edition.working(button, async () => {
            let made;
            try {
                made = await API.post(`/edition/reminders/money/${line}`, null, { readOnly: true });
            } catch (err) {
                if (err.status !== 409) throw err;
                toast(err.message, 'error');
                await App.navigate(location.hash);
                return;
            }
            EditionInbox.count();
            location.hash = `#/inbox/${encodeURIComponent(made.item)}`;
        });
    },

    // ------------------------------------------------------------ the letters

    async view() {
        const now = await API.get('/edition/reminders');
        Object.assign(EditionReminders, { _said: '', _kinder: null, _changed: false });
        for (const kept of [EditionReminders._ticks, EditionReminders._typed, EditionReminders._faults]) kept.clear();
        EditionReminders._now = now;
        // the test mode's own notice goes on top of what sends email
        openModal('Payment reminders', `<div data-sends-email><div id="ed-letters" class="ed-item">${EditionReminders._html()}</div></div>`, { onClose: EditionReminders._closed });
        App._dialogUnder = '#/inbox';  // closing it leaves the Inbox, not this address
        EditionReminders._fit();
    },

    // What was typed is kept, however the dialog closes.
    _closed() {
        const left = EditionReminders._saveAll().catch(() => {});
        setTimeout(async () => {
            await left;
            if (!EditionReminders._changed) return;
            EditionReminders._changed = false;
            await EditionInbox._again();
            EditionInbox.count();
        }, 0);
    },

    async _again(said) {
        EditionReminders._now = await API.get('/edition/reminders');
        if (said !== undefined) EditionReminders._said = said;
        EditionReminders._draw();
    },

    _draw() {
        const at = $('#ed-letters');
        if (!at) return;
        const open = [...at.querySelectorAll('details[open][id]')].map(d => d.id);
        at.innerHTML = EditionReminders._html();
        for (const id of open) { const d = document.getElementById(id); if (d) d.open = true; }
        App.hideWriteControls(at);
        App.lockForms(at);
        EditionReminders._fit();
    },

    // A letter is read whole, not through a window of three lines.
    _fit() {
        for (const box of $$('#ed-letters textarea')) {
            box.style.height = 'auto';
            box.style.height = `${box.scrollHeight + 2}px`;
        }
    },

    _html() {
        const { letters, left, off } = EditionReminders._now;
        const said = `<p id="ed-letters-said" class="note--plain ed-note" role="status" tabindex="-1"${EditionReminders._said ? '' : ' hidden'}>${escapeHtml(EditionReminders._said)}</p>`;
        if (off) return said + EditionReminders._offHtml(off);
        const some = letters.length > 0;
        return `${said}${some ? `<p class="ed-lead">Read each letter. You can change it here. Only the ticked ones go out, each with its ${T('invoice')} attached.</p>
                <ul class="ed-letters">${letters.map(EditionReminders._letterHtml).join('')}</ul>${EditionReminders._kinderHtml()}`
            : `<div class="empty-state"><p>Nobody needs a reminder now.</p></div>`}
            ${left.length ? EditionReminders._leftHtml(left) : ''}${EditionReminders._oftenHtml()}
            <p id="ed-letters-many" class="ed-why" role="status"></p>
            <div class="form-actions ed-actions"><button type="button" class="btn btn-secondary" onclick="closeModal()">Close</button>
                ${some ? `<button type="button" id="ed-letters-send" class="btn btn-primary" data-write onclick="EditionReminders.send(this)"${EditionReminders._picks().length ? '' : ' disabled'}>${EditionReminders._sendText()}</button>` : ''}</div>`;
    },

    _days(n) { return `${Number(n)} day${Number(n) === 1 ? '' : 's'}`; },

    _letterHtml(x) {
        const id = Number(x.invoice_id);
        const typed = EditionReminders._typed.get(id) || x;
        const fault = EditionReminders._faults.get(id);
        const name = escapeHtml(x.customer);
        const nth = x.nth === 'last' ? 'Last reminder' : `${escapeHtml(x.nth)} reminder`;
        return `<li class="ed-letter" data-invoice="${id}">
            <div class="ed-letter__top"><label><input type="checkbox" data-write data-tick aria-label="Send the reminder to ${name}"${EditionReminders._ticked(x) ? ' checked' : ''} onchange="EditionReminders.tick(this)"> ${name}</label>
                <span>${escapeHtml(x.balance_text)}</span></div>
            <div class="ed-meta">${T('Invoice')} ${escapeHtml(x.number)}${x.about ? ` of ${escapeHtml(x.about)}` : ''}, ${EditionReminders._days(x.days)} late. ${nth}. To ${escapeHtml(x.to)}${x.copies.length ? `, copy to ${escapeHtml(x.copies.join(', '))}` : ''}.
                <a href="#/customers/${Number(x.customer_id)}">Change the address</a></div>
            ${x.why ? `<div class="ed-why">${escapeHtml(Terms.text(x.why))}${(x.looks || []).map(l => ` <a href="${escapeHtml(l.hash)}">${escapeHtml(l.text)}</a>`).join('')}</div>` : ''}
            ${x.error ? `<div class="ed-why">The last try did not go out. ${escapeHtml(x.error)}</div>` : ''}
            <div class="form-group"><label for="ed-letter-s${id}">Subject</label><input type="text" id="ed-letter-s${id}" data-write data-part="subject" maxlength="200" value="${escapeHtml(typed.subject)}" oninput="EditionReminders.typing(this)" onchange="EditionReminders.typed(this)"></div>
            <div class="form-group"><label for="ed-letter-b${id}">Text</label><textarea id="ed-letter-b${id}" data-write data-part="body" maxlength="5000" oninput="EditionReminders.typing(this)" onchange="EditionReminders.typed(this)">${escapeHtml(typed.body)}</textarea></div>
            <p class="ed-error" role="alert" data-fault>${fault ? escapeHtml(fault) : ''}</p>
            <div class="ed-letter__do"><span data-how>${EditionReminders._howHtml(x)}</span>
                <details id="ed-leave-${id}" class="ed-leave" data-write><summary>Leave this one out</summary><div>
                    <button type="button" class="btn btn-sm btn-secondary" aria-label="There is a dispute with ${name}" onclick="EditionReminders.leave(this, 'dispute')">There is a dispute</button>
                    <span class="ed-leave__later"><label for="ed-leave-d${id}">Ask again on</label> <input type="date" id="ed-leave-d${id}" value="${EditionReminders._inDays(14)}">
                        <button type="button" class="btn btn-sm btn-secondary" aria-label="Ask me again about ${name} on that day" onclick="EditionReminders.leave(this, 'later')">Ask again then</button></span>
                    <button type="button" class="btn btn-sm btn-secondary" aria-label="Never remind ${name} of this ${T('invoice')}" onclick="EditionReminders.leave(this, 'never')">Never for this ${T('invoice')}</button></div></details></div>
        </li>`;
    },

    _howHtml(x) {
        if (x.how === 'plain') return '';
        return `<span class="ed-meta">${x.how === 'ai' ? 'The kinder text.' : 'Your own words.'}</span>
            <button type="button" class="btn btn-sm btn-secondary" data-write aria-label="Back to the plain text for ${escapeHtml(x.customer)}" onclick="EditionReminders.plain(this)">Back to the plain text</button>`;
    },

    _inDays(n) {
        const day = new Date();
        day.setDate(day.getDate() + n);
        return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`;
    },

    _offHtml(off) {
        const [href, focus] = EditionReminders.TURN_ON[off.code] || [];
        return `<div class="empty-state"><p>${escapeHtml(Terms.text(off.text))}</p>
            ${off.code === 'ours' ? '<p><button type="button" class="btn btn-primary" data-write onclick="EditionReminders.again(this)">Write them again</button></p>' : ''}
            ${href ? `<p data-admin><a href="${href}" onclick="EditionReminders._to('${focus}')">Open ${href === '#/settings' ? 'Settings' : 'Automatic Emails'}</a></p>` : ''}</div>
            <div class="form-actions ed-actions"><button type="button" class="btn btn-secondary" onclick="closeModal()">Close</button></div>`;
    },

    _to(focus) {
        try { if (focus) sessionStorage.setItem('settings_focus', focus); } catch (e) { /* it opens at its top */ }
    },

    _leftHtml(left) {
        return `<details id="ed-left" class="ed-part"><summary>No letter for ${left.length} late ${left.length === 1 ? T('invoice') : T('invoices')}</summary><ul class="ed-left">${left.map(x => `<li data-invoice="${Number(x.invoice_id)}">
            <a href="#/customers/${Number(x.customer_id)}">${escapeHtml(x.customer)}</a>, ${T('Invoice')} ${escapeHtml(x.number)}, ${escapeHtml(x.balance_text)}, ${EditionReminders._days(x.days)} late. ${escapeHtml(Terms.text(x.why))}
            ${x.code === 'hold' ? `<button type="button" class="btn btn-sm btn-secondary" data-write aria-label="Remind ${escapeHtml(x.customer)} of ${T('invoice')} ${escapeHtml(x.number)} again" onclick="EditionReminders.free(this)">Remind them again</button>` : ''}</li>`).join('')}</ul></details>`;
    },

    _oftenHtml() {
        return `<details id="ed-often" class="ed-part" data-write><summary>How often</summary>
            <div class="ed-often"><label for="ed-gap">A ${T('customer')} gets at most one reminder every</label> <input type="number" id="ed-gap" min="1" max="60" step="1" value="${Number(EditionReminders._now.gap)}"> days
                <button type="button" class="btn btn-sm btn-secondary" onclick="EditionReminders.often(this)">Save</button></div>
            <p><button type="button" class="btn btn-sm btn-secondary" onclick="EditionReminders.stop(this)">Do not prepare reminders any more</button></p></details>`;
    },

    // ------------------------------------------------------ ticks and typing

    _ticked(x) {
        const said = EditionReminders._ticks.get(Number(x.invoice_id));
        if (said !== undefined) return said;
        const usual = EditionReminders._now.letters.filter(y => y.picked).slice(0, EditionReminders._now.most);
        return usual.includes(x);
    },

    _picks() { return EditionReminders._now.letters.filter(EditionReminders._ticked); },

    _sendText() {
        const n = EditionReminders._picks().length;
        return n ? `Send ${n} reminder${n === 1 ? '' : 's'}` : 'Tick the ones to send';
    },

    _of(el) { return Number(el.closest('[data-invoice]').dataset.invoice); },
    _letter(id) { return EditionReminders._now.letters.find(x => x.invoice_id === id); },

    tick(box) {
        EditionReminders._ticks.set(EditionReminders._of(box), box.checked);
        EditionReminders._count();
    },

    _count() {
        const button = $('#ed-letters-send');
        if (!button) return;
        const n = EditionReminders._picks().length;
        const { most } = EditionReminders._now;
        button.textContent = EditionReminders._sendText();
        button.disabled = !n || n > most;
        $('#ed-letters-many').textContent = n > most ? `One press sends at most ${most}. Untick some.` : '';
    },

    typing(el) {
        if (!el.isConnected) return;  // drawn anew under the person's hands: what was typed is known
        const id = EditionReminders._of(el);
        const x = EditionReminders._letter(id);
        const now = EditionReminders._typed.get(id) || { subject: x.subject, body: x.body };
        EditionReminders._typed.set(id, { ...now, [el.dataset.part]: el.value });
        if (el.tagName === 'TEXTAREA') EditionReminders._fit();
    },

    // left with the Tab key or the pointer: kept
    typed(el) {
        if (!el.isConnected) return true;
        EditionReminders.typing(el);
        return EditionReminders._save(EditionReminders._of(el));
    },

    // One after the other: a letter saved twice at once would refuse itself.
    _save(id) {
        const before = EditionReminders._saving || Promise.resolve();
        const mine = before.catch(() => {}).then(() => EditionReminders._put(id));
        EditionReminders._saving = mine;
        return mine;
    },

    // true: what is on the page is what the server has
    async _put(id) {
        const typed = EditionReminders._typed.get(id);
        const x = EditionReminders._letter(id);
        if (!typed || !x) return true;
        if (typed.subject === x.subject && typed.body === x.body) { EditionReminders._typed.delete(id); return true; }
        const row = () => $(`#ed-letters .ed-letter[data-invoice="${id}"]`);
        try {
            const made = await API.put(`/edition/reminders/${id}`, { hash: x.hash, subject: typed.subject, body: typed.body }, { readOnly: true });
            EditionReminders._faults.delete(id);
            // typed on meanwhile: that is saved when they are done
            if (EditionReminders._typed.get(id) === typed) EditionReminders._typed.delete(id);
            EditionReminders._now.letters = EditionReminders._now.letters.map(y => (y.invoice_id === id ? made : y));
            if (row()) {
                row().querySelector('[data-how]').innerHTML = EditionReminders._howHtml(made);
                row().querySelector('[data-fault]').textContent = '';
            }
            return true;
        } catch (err) {
            EditionReminders._faults.set(id, `Not saved: ${err.message}`);
            // what it is now, with the person's words still in it
            if (err.status === 409) await EditionReminders._again().catch(() => {});
            else if (row()) row().querySelector('[data-fault]').textContent = EditionReminders._faults.get(id);
            return false;
        }
    },

    async _saveAll() {
        let all = true;
        for (const id of [...EditionReminders._typed.keys()]) all = await EditionReminders._save(id) && all;
        return all;
    },

    plain(button) {
        const id = EditionReminders._of(button);
        return Edition.working(button, async () => {
            await API.put(`/edition/reminders/${id}`, { plain: true }, { readOnly: true });
            EditionReminders._typed.delete(id);
            EditionReminders._faults.delete(id);
            await EditionReminders._again();
        });
    },

    // ----------------------------------------------------------- the presses

    send(button) {
        return Edition.working(button, async () => {
            if (!await EditionReminders._saveAll()) {
                toast('A change could not be saved, so nothing was sent. Look at the letter that says so.', 'error');
                return;
            }
            const picks = EditionReminders._picks();
            if (!picks.length) return;
            const names = new Map(picks.map(x => [x.invoice_id, x.customer]));
            const { results } = await API.post('/edition/reminders/send', { letters: picks.map(x => ({ invoice_id: x.invoice_id, hash: x.hash })) }, { readOnly: true });
            EditionReminders._changed = true;
            for (const r of results) if (r.state === 'sent') EditionReminders._ticks.delete(r.invoice_id);
            const sent = results.filter(r => r.state === 'sent').length;
            const rest = results.filter(r => r.reason).map(r => `${names.get(r.invoice_id)}: ${r.reason}`);
            await EditionReminders._again([`Sent: ${sent}.`, ...rest].join(' '));
            EditionInbox.count();
            const said = $('#ed-letters-said');
            if (said) { said.focus({ preventScroll: true }); said.scrollIntoView({ block: 'center' }); }
        }).finally(() => EditionReminders._count());
    },

    leave(button, kind) {
        const id = EditionReminders._of(button);
        const body = { kind };
        if (kind === 'later') body.until = $(`#ed-leave-d${id}`).value || null;
        const name = EditionReminders._letter(id).customer;
        return Edition.working(button, async () => {
            await API.post(`/edition/reminders/${id}/hold`, body, { readOnly: true });
            EditionReminders._typed.delete(id);
            EditionReminders._changed = true;
            await EditionReminders._again(`${name} is left out${kind === 'later' ? ` until ${formatDate(body.until)}` : ''}. You can take that back below, under "No letter".`);
        });
    },

    free(button) {
        const id = EditionReminders._of(button);
        return Edition.working(button, async () => {
            await API.del(`/edition/reminders/${id}/hold`);
            EditionReminders._changed = true;
            await EditionReminders._again('');
        });
    },

    async _choose(button, what, said) {
        await Edition.working(button, async () => {
            await API.put('/edition/reminders/settings', what, { readOnly: true });
            EditionReminders._changed = true;
            await EditionReminders._again(said);
        });
    },

    often(button) { return EditionReminders._choose(button, { gap: Number($('#ed-gap').value) }, 'Saved.'); },
    stop(button) { return EditionReminders._choose(button, { on: false }, ''); },
    again(button) { return EditionReminders._choose(button, { on: true }, ''); },

    // ------------------------------------------------- a kinder text, once

    _kinderHtml() {
        const { kinder, where_text } = EditionReminders._now;
        if (EditionReminders._kinder) {
            return EditionReminders._kinder.map((k, n) => `<section class="ed-kinder" data-kinder="${n}" aria-label="The kinder text"><h3>${EditionReminders._kinder.length > 1 ? `The kinder text for: ${escapeHtml(k.label)}` : 'The kinder text'}</h3>
                ${k.why ? `<p class="ed-why">${escapeHtml(k.why)}</p><button type="button" class="btn btn-sm btn-secondary" onclick="EditionReminders.keepMine(this)">Close this</button>`
                : `<p><strong>${escapeHtml(k.example.subject)}</strong></p><p class="ed-kinder__text">${escapeHtml(k.example.body)}</p>
                    <button type="button" class="btn btn-sm btn-primary" data-write onclick="EditionReminders.useKinder(this)">Use this text</button>
                    <button type="button" class="btn btn-sm btn-secondary" onclick="EditionReminders.keepMine(this)">Keep mine</button>`}</section>`).join('');
        }
        return kinder ? `<p class="ed-part" data-write><button type="button" class="btn btn-sm btn-secondary" onclick="EditionReminders.askKinder(this)">Write them more kindly</button>
            ${where_text ? `<span class="ed-where">${escapeHtml(where_text)}</span>` : ''} <span class="ed-meta">Only your text goes to the AI: no name, no amount.</span></p>` : '';
    },

    askKinder(button) {
        return Edition.working(button, async () => {
            await EditionReminders._saveAll();
            EditionReminders._kinder = (await API.post('/edition/reminders/kinder', null, { readOnly: true })).texts;
            EditionReminders._draw();
            const at = $('.ed-kinder');
            if (at) { at.scrollIntoView({ block: 'center' }); focusFor(at.querySelector('button'), _byKeyboard()); }
        });
    },

    useKinder(button) {
        const k = EditionReminders._kinder[Number(button.closest('[data-kinder]').dataset.kinder)];
        return Edition.working(button, async () => {
            const { letters } = await API.put('/edition/reminders/kinder', { rule_id: k.rule_id, subject: k.subject, body: k.body }, { readOnly: true });
            EditionReminders._drop(k);
            await EditionReminders._again(`${letters} letter${letters === 1 ? ' has' : 's have'} the kinder text now.`);
        });
    },

    keepMine(button) {
        EditionReminders._drop(EditionReminders._kinder[Number(button.closest('[data-kinder]').dataset.kinder)]);
        EditionReminders._draw();
    },

    _drop(k) {
        const rest = EditionReminders._kinder.filter(x => x !== k);
        EditionReminders._kinder = rest.length ? rest : null;
    },

    // ------------------------------------------ on upstream's Collections page

    _line: '',

    // For who decides: what its big button does, beside the letters that wait.
    async _ask() {
        EditionReminders._line = '';
        if (App.isLocked()) return;
        const now = await API.get('/edition/reminders').catch(() => null);
        if (!now) return;
        const at = `<a href="${EditionReminders.AT}">`;
        if (now.off && now.off.code === 'auto') EditionReminders._line = 'Reminders go out by themselves, without asking. Settings has the switch.';
        else if (now.off && now.off.code === 'ours') EditionReminders._line = `PraxeumBooks writes no reminders for you to read first. ${at}Change that</a>`;
        else if (now.letters && now.letters.length) EditionReminders._line = `${at}Reminders wait in your Inbox</a> for your yes. "Send due reminders" here sends the firmest text at once.`;
    },
};

Edition.install('payment reminders', () => {
    EditionInbox.MORE.money = EditionReminders.moneyHtml;
    EditionInbox.MORE.reminders = EditionReminders.cardHtml;
    App.routes['/payment-reminders'] = { page: 'inbox', label: 'Payment reminders',
        render: () => App.withDocument(() => EditionInbox.render(), () => EditionReminders.view()), mount: () => EditionInbox.mount() };
    Edition.afterRender(CollectionsPage, root => {
        if (EditionReminders._line) root.querySelector('.page-header').insertAdjacentHTML('afterend', `<p class="note--plain ed-note" id="ed-collections">${EditionReminders._line}</p>`);
    });
    const render = CollectionsPage.render;
    CollectionsPage.render = async function (...args) {
        await EditionReminders._ask();
        return render.apply(this, args);
    };
});
