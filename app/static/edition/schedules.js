/* A recurring invoice's own choice: made when somebody presses, prepared and
   asked about in the Inbox, or made and emailed by itself. Shown on Recurring
   Invoices and on Memorized Transactions as a button that opens a dialog. */

const EditionSchedules = {
    // {schedule id: rule}; null when the server did not say, and then
    // upstream's pages stay as they are
    _rules: null,
    _open: null,
    _aDay: null,  // how many go out by themselves on one day, as the server counts

    MODES: {
        press: ['Only when I press', () => `Nothing happens by itself. You make each ${T('invoice')} with Enter now or Generate.`],
        ask: ['Prepare and ask me', () => `On its date the ${T('invoice')} waits in your Inbox. It is made and emailed when you say yes.`],
        auto: ['Create and send without asking', () => `On its date the ${T('invoice')} is made and emailed. If anything is unusual, it waits in your Inbox instead.`],
    },

    async _load() {
        EditionSchedules._rules = await API.get('/edition/schedules').then(r => {
            EditionSchedules._aDay = Number(r.a_day) || null;
            return r.rules || {};
        }, () => null);
    },

    _rule(id) { return (EditionSchedules._rules || {})[id] || { mode: 'press' }; },

    buttonHtml(id, name) {
        const rule = EditionSchedules._rule(id);
        const label = EditionSchedules.MODES[rule.mode][0];
        const held = rule.suspended ? (rule.off ? 'Stopped: nothing happens by itself now' : 'Stopped: it asks you for now')
            : rule.waiting_for_sign_in ? 'Waiting for someone to sign in' : escapeHtml(rule.note || '');
        const note = held ? `<div class="ed-why">${held}</div>` : '';
        if (App.isLocked()) return label + note;
        return `<button type="button" class="btn btn-sm btn-secondary" data-write data-schedule="${Number(id)}" aria-label="${label}. Change this for ${escapeHtml(name || '')}" onclick="EditionSchedules.show(${Number(id)})">${label}</button>${note}`;
    },

    // The recurring list draws its rows again on every sort and page turn,
    // so the column goes in where they are drawn.
    _withColumn(opts) {
        const columns = opts.columns.slice();
        columns.splice(columns.length - 1, 0, 'On its date');
        return { ...opts, columns, row: r => opts.row(r).replace('<td class="actions">', `<td>${EditionSchedules.buttonHtml(r.id, r.customer_name)}</td><td class="actions">`) };
    },

    async show(id) {
        let r;
        let row;
        let own;  // where its invoices go when nothing is typed here
        let rule;
        try {
            let rows;
            // the choice anew: the customer's address may have changed since the list was drawn
            [r, rows] = await Promise.all([API.get(`/recurring/${Number(id)}`), API.get('/memorized'), EditionSchedules._load()]);
            rule = EditionSchedules._rule(id);
            row = rows.find(m => m.kind === 'invoice' && m.id === Number(id)) || {};
            own = { to: rule.own_to ?? ((await API.get(`/customers/${Number(r.customer_id)}`)).email || ''), cc: rule.own_cc || '' };
        } catch (err) { toast(err.message, 'error'); return; }
        const amount = row.amount ? String(row.amount) : '';
        EditionSchedules._open = { ...r, own, amount };
        const year = todayISO().replace(/^\d+/, y => Number(y) + 1).replace('-02-29', '-02-28');
        const address = n => `aria-describedby="ed-own-${n}" oninput="EditionSchedules.whose()"`;
        const field = (n, label, type, value, extra = '', below = '') => `<div class="form-group"><label for="ed-auto-${n}">${label}</label>
            <input type="${type}" id="ed-auto-${n}" value="${escapeHtml(value || '')}" ${extra}>${below}</div>`;
        openModal(`${r.customer_name || T('Recurring Invoices')}: on its date`, `<form id="ed-schedule" onsubmit="EditionSchedules.save(event)" data-amount-form>
            <p class="ed-part">${r.is_active ? `Next on ${formatDate(r.next_due)}${amount ? `, ${formatCurrency(amount)}` : ''}.` : 'This schedule is paused or has ended: nothing is made until it is resumed.'}</p>
            ${rule.suspended ? `<p class="note--caution ed-note">${rule.off ? escapeHtml(rule.suspended) : `It asks you for now. ${escapeHtml(rule.suspended)} Save your choice again to start it again.`}</p>` : ''}
            ${rule.note ? `<p class="note--caution ed-note">The last ${T('invoice')} went out, but not to everyone. ${escapeHtml(rule.note)}</p>` : ''}
            <fieldset class="ed-modes"><legend>When the date comes</legend>
                ${Object.entries(EditionSchedules.MODES).map(([mode, [label, text]]) => `<label class="ed-mode"><input type="radio" name="mode" value="${mode}"${mode === rule.mode ? ' checked' : ''} onchange="EditionSchedules.chosen()">
                    <span><strong>${label}</strong><br>${text()}</span></label>`).join('')}
            </fieldset>
            <fieldset id="ed-where" class="ed-part" disabled hidden><legend>Where it goes</legend>
                <div class="form-grid">
                    ${field('to', 'Email it to', 'email', rule.recipient || own.to, address('to'), '<p class="ed-meta" id="ed-own-to"></p>')}
                    ${field('cc', 'Copy to', 'text', rule.cc ?? rule.sends_cc, address('cc'), '<p class="ed-meta" id="ed-own-cc"></p>')}
                </div>
            </fieldset>
            <fieldset id="ed-auto" class="ed-part" disabled hidden><legend>How far it may go</legend>
                <div class="form-grid">
                    ${field('max', 'Never more than *', 'number', rule.max_amount || amount, 'class="money" data-field="max_amount" step="any" required')}
                    ${field('until', 'Ask me again after *', 'date', rule.ends_on || r.end_date || year, 'required')}
                    ${field('password', 'Your password *', 'password', '', 'required autocomplete="current-password"')}
                </div>
                <p class="ed-meta">Each one is recorded under your name. A changed schedule, a larger amount or an email that does not go out makes it ask you again.</p>
                ${EditionSchedules._aDay ? `<p class="ed-meta">At most ${EditionSchedules._aDay} ${T('invoices')} a day go out by themselves, all schedules together. The others wait in your Inbox.</p>` : ''}
            </fieldset>
            <p id="ed-error" class="ed-error" role="alert"></p>
            <div class="form-actions ed-actions">
                <button type="button" class="btn btn-secondary" onclick="closeModal()">Cancel</button>
                ${r.is_active ? '<button type="button" class="btn btn-secondary" data-write onclick="EditionSchedules.skip(this)">Skip this one</button>' : ''}
                <button type="submit" class="btn btn-primary" data-write>Save</button>
            </div></form>`);
        EditionSchedules.chosen();
        EditionSchedules.whose();
    },

    // The addresses as the choice keeps them: null is the customer's own, as
    // it is on the day. No copies while there are contacts to copy is "nobody".
    _addresses() {
        const { own } = EditionSchedules._open;
        const list = s => s.toLowerCase().split(/[,;]/).map(a => a.trim()).filter(Boolean);
        const typed = n => $(`#ed-auto-${n}`).value.trim();
        const to = typed('to');
        const copies = s => list(s).filter(a => a !== to.toLowerCase()).sort().join();
        return {
            recipient: !to || to.toLowerCase() === own.to.toLowerCase() ? null : to,
            cc: copies(typed('cc')) === copies(own.cc) ? null : typed('cc'),
        };
    },

    // says under each field whose addresses these are
    whose() {
        const { own } = EditionSchedules._open;
        const { recipient, cc } = EditionSchedules._addresses();
        const asks = 'If that changes, you are asked before anything goes there.';
        $('#ed-own-to').textContent = recipient === null ? (own.to ? `The customer's own address. ${asks}` : 'The customer has no address on file.')
            : own.to ? `Not the customer's own address, which is ${own.to}.` : 'Kept here only: the customer has no address on file.';
        $('#ed-own-cc').textContent = cc === null ? (own.cc ? `The customer's contacts who get invoices. ${asks}` : 'Nobody: no contact of this customer gets invoices.')
            : own.cc ? `${cc ? 'Not the' : 'Nobody gets a copy. The'} customer's contacts who get invoices${cc ? ', who are' : ' are'} ${own.cc}.` : 'Kept here only: no contact of this customer gets invoices.';
    },

    // a disabled group's fields are neither required nor sent
    chosen() {
        const mode = $('#ed-schedule').mode.value;
        const group = (id, off) => { $(id).hidden = $(id).disabled = off; };
        group('#ed-where', mode === 'press');
        group('#ed-auto', mode !== 'auto');
        // asked first, an invoice may also be made without an email
        $('#ed-auto-to').required = mode === 'auto';
        $('label[for="ed-auto-to"]').textContent = mode === 'auto' ? 'Email it to *' : 'Email it to';
    },

    async save(e) {
        e.preventDefault();
        const { id, customer_id, amount } = EditionSchedules._open;
        const mode = e.target.mode.value;
        const form = e.target;
        if (mode !== 'press' && mode !== EditionSchedules._rule(id).mode && !await EditionSchedules._both({ id: customer_id }, amount, id)) return;
        const button = form.querySelector('[type="submit"]');
        const value = n => $(`#ed-auto-${n}`).value.trim();
        const body = mode === 'auto'
            ? { mode, max_amount: value('max'), ends_on: value('until'), ...EditionSchedules._addresses(), password: $('#ed-auto-password').value }
            : { mode, ...(mode === 'ask' ? EditionSchedules._addresses() : {}) };
        button.disabled = true;
        try {
            await API.put(`/edition/schedules/${Number(id)}`, body);
        } catch (err) {
            button.disabled = false;
            if (!AmountProblem.show(form, err)) $('#ed-error').textContent = err.message;
            return;
        }
        toast(`Saved: ${EditionSchedules.MODES[mode][0]}`);
        await EditionSchedules._again(id);
    },

    async skip(button) {
        const { id, next_due } = EditionSchedules._open;
        if (await EditionSchedules.skipOne(id, next_due, button)) await EditionSchedules._again(id);
    },

    _wentOut: null,

    // Asked, then sent. True when it was skipped. The Inbox uses it too.
    async skipOne(id, occurrence, button) {
        if (!await askConfirm(`Skip the ${T('invoice')} of ${formatDate(occurrence)}? It is not made, and the schedule goes on to its next date.`)) return false;
        button.disabled = true;
        try {
            await API.post(`/edition/schedules/${Number(id)}/skip`, { occurrence });
            toast(`Skipped: ${formatDate(occurrence)}`);
            return true;
        } catch (err) {
            button.disabled = false;
            toast(err.message, 'error');
            return false;
        }
    },

    // ------------------------------------------------- lines in the Inbox

    // What is due and nobody was told of. It opens the page with the buttons.
    // Only those who may press them are told (routes._more), so: data-write.
    dueHtml(v) {
        const said = r => `${r.name}, ${formatCurrency(r.amount)} (${formatDate(r.date)})`;
        const more = Number(v.count) - Math.min(v.rows.length, 5);
        const text = `Due and waiting for you: ${v.rows.slice(0, 5).map(said).join('; ')}${more > 0 ? `; and ${more} more` : ''}`;
        const stuck = v.rows.filter(r => r.why);
        const invoices = v.rows.some(r => r.kind === 'invoice');
        return `<section class="ed-group" data-write aria-labelledby="ed-h-due"><h3 id="ed-h-due">Due</h3><ul class="ed-cards"><li class="ed-card ed-card--look" data-due>
            <div class="ed-card__what"><a class="ed-title" href="#/memorized">${escapeHtml(text)}</a>
                ${stuck.map(r => `<div class="ed-why">${escapeHtml(`${r.name} could not be entered: ${r.why}`)}${r.same ? ` <button type="button" class="tx-plain" data-same="${Number(r.id)}" data-date="${escapeHtml(r.date)}" onclick="EditionSchedules.sameOne(${Number(r.id)}, this.dataset.date, this)">It is the same one</button>` : ''}</div>`).join('')}
                <div class="ed-meta">Nothing is made or entered until you press Enter now there.${invoices ? ` To find your recurring ${T('invoices')} here on their dates, choose "Prepare and ask me" beside them.` : ''}</div></div>
            <div class="ed-card__do"><a class="btn btn-primary" href="#/memorized" aria-label="Open what is due">Open</a></div></li></ul></section>`;
    },

    async sameOne(id, occurrence, button) {
        if (!await askConfirm(`Your books have the one of ${formatDate(occurrence)} already? It is not entered again, and the next one comes on its own date.`)) return;
        await EditionInbox._doing(button, async () => {
            const { next_date } = await API.post(`/edition/schedules/memorized/${Number(id)}/same`, { occurrence });
            toast(`The next one is ${formatDate(next_date)}`);
        }, true);
    },

    // To be read, not to be done: it counts for nothing.
    wentOutHtml(v) {
        EditionSchedules._wentOut = v;
        const n = Number(v.count);
        return `<p class="ed-meta" id="ed-went-out">Went out by ${n === 1 ? 'itself' : 'themselves'} this week: ${n} ${n === 1 ? T('invoice') : T('invoices')}, ${formatCurrency(v.amount)}.
            <button type="button" class="tx-plain" onclick="EditionSchedules.showWentOut()">${n === 1 ? 'Show it' : 'Show them'}</button></p>`;
    },

    showWentOut() {
        const v = EditionSchedules._wentOut;
        const left = Number(v.count) - v.rows.length;
        openModal('Went out by themselves this week', `<ul class="ed-cards">${v.rows.map(r => `<li class="ed-card"><div class="ed-card__what">
                <a class="ed-title" href="#/invoices/${Number(r.id)}">${escapeHtml(`${T('Invoice')} ${r.number}: ${r.customer}, ${formatCurrency(r.amount)}`)}</a>
                <div class="ed-meta">Emailed${r.to ? ` to ${escapeHtml(r.to)}` : ''}, ${EditionInbox._when(r.at)}</div></div></li>`).join('')}</ul>
            ${left > 0 ? `<p class="ed-meta">And ${left} more. The ${T('invoices')} page has them all.</p>` : ''}
            <div class="form-actions"><button type="button" class="btn btn-secondary" onclick="closeModal()">Close</button></div>`);
    },

    // An invoice typed on its form for what a schedule bills as well: asked
    // before it is saved. Upstream asks about the credit limit at that moment.
    // `besides`: a schedule's own choice, beside another schedule of theirs.
    async _both(customer, amount, besides = null) {
        let said;
        try { said = await API.get(`/edition/schedules/same?customer_id=${Number(customer.id)}&amount=${(Number(amount) || 0).toFixed(2)}${besides ? `&besides=${Number(besides)}` : ''}`); } catch (err) { return true; }
        if (!said || !said.text) return true;
        return await askConfirm(`${said.text} ${besides ? `Press OK to have both go on. Each makes ${T('invoices')} of its own.` : 'Press OK to make this one too.'}`);
    },

    async _again(id) {
        closeModal();
        await App.navigate(location.hash);
        const button = $(`[data-schedule="${Number(id)}"]`);
        if (button) focusFor(button, _byKeyboard());
    },
};

Edition.install('the choice of a recurring invoice', () => {
    for (const page of [RecurringPage, MemorizedPage]) {
        const render = page.render;
        page.render = async function (...args) {
            await EditionSchedules._load();
            return render.apply(this, args);
        };
    }
    const draw = window.listViewHtml;
    window.listViewHtml = function (opts) {
        return draw.call(this, opts && opts.id === 'rec-list' && EditionSchedules._rules ? EditionSchedules._withColumn(opts) : opts);
    };
    const limit = InvoicesPage.creditLimitOk;
    InvoicesPage.creditLimitOk = async function (customer, owed, editingId = null, ...rest) {
        return await limit.call(this, customer, owed, editingId, ...rest) && (!!editingId || !customer || await EditionSchedules._both(customer, owed));
    };
    // Duplicate is the quickest way to bill last month's customer again, and
    // asks nothing itself. (Convert to Invoice asks through creditLimitOk.)
    const duplicate = InvoicesPage.duplicate;
    InvoicesPage.duplicate = async function (id, ...rest) {
        let inv = null;
        try { inv = await API.get(`/invoices/${Number(id)}`); } catch (err) { /* upstream says it */ }
        if (inv && !inv.is_sales_receipt && !await EditionSchedules._both({ id: inv.customer_id }, inv.total)) return;
        return await duplicate.call(this, id, ...rest);
    };
    const mode = MemorizedPage.modeHtml;
    MemorizedPage.modeHtml = function (r) {
        return r.kind === 'invoice' && EditionSchedules._rules ? EditionSchedules.buttonHtml(r.id, r.name) : mode.call(this, r);
    };
    // the page's own note says a recurring invoice always waits for a press
    Edition.afterRender(MemorizedPage, root => {
        const note = EditionSchedules._rules && root.querySelector('#mem-auto-enter')?.closest('label').querySelector('.hint-pop-body');
        if (note) note.append(` A recurring ${T('invoice')} whose Mode is "Prepare and ask me" or "Create and send without asking" follows that choice instead.`);
    });
});
