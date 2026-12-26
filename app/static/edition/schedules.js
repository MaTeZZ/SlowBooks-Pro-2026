/* A recurring invoice's own choice: made when somebody presses, prepared and
   asked about in the Inbox, or made and emailed by itself. Shown on Recurring
   Invoices and on Memorized Transactions as a button that opens a dialog. */

const EditionSchedules = {
    // {schedule id: rule}; null when the server did not say, and then
    // upstream's pages stay as they are
    _rules: null,
    _open: null,

    MODES: {
        press: ['Only when I press', () => `Nothing happens by itself. You make each ${T('invoice')} with Enter now or Generate.`],
        ask: ['Prepare and ask me', () => `On its date the ${T('invoice')} waits in your Inbox. It is made and emailed when you say yes.`],
        auto: ['Create and send without asking', () => `On its date the ${T('invoice')} is made and emailed. If anything is unusual, it waits in your Inbox instead.`],
    },

    async _load() {
        EditionSchedules._rules = await API.get('/edition/schedules').then(r => r.rules || {}, () => null);
    },

    _rule(id) { return (EditionSchedules._rules || {})[id] || { mode: 'press' }; },

    buttonHtml(id, name) {
        const rule = EditionSchedules._rule(id);
        const label = EditionSchedules.MODES[rule.mode][0];
        const held = rule.suspended ? 'Stopped: it asks you for now' : rule.waiting_for_sign_in ? 'Waiting for someone to sign in' : '';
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
        let to = '';
        const rule = EditionSchedules._rule(id);
        try {
            let rows;
            [r, rows] = await Promise.all([API.get(`/recurring/${Number(id)}`), API.get('/memorized')]);
            row = rows.find(m => m.kind === 'invoice' && m.id === Number(id)) || {};
            to = rule.recipient || rule.sends_to || (await API.get(`/customers/${Number(r.customer_id)}`)).email || '';
        } catch (err) { toast(err.message, 'error'); return; }
        EditionSchedules._open = r;
        const amount = row.amount ? String(row.amount) : '';
        const year = todayISO().replace(/^\d+/, y => Number(y) + 1).replace('-02-29', '-02-28');
        const field = (n, label, type, value, extra = '') => `<div class="form-group"><label for="ed-auto-${n}">${label}</label>
            <input type="${type}" id="ed-auto-${n}" value="${escapeHtml(value || '')}" ${extra}></div>`;
        openModal(`${r.customer_name || T('Recurring Invoices')}: on its date`, `<form id="ed-schedule" onsubmit="EditionSchedules.save(event)" data-amount-form>
            <p class="ed-part">${r.is_active ? `Next on ${formatDate(r.next_due)}${amount ? `, ${formatCurrency(amount)}` : ''}.` : 'This schedule is paused or has ended: nothing is made until it is resumed.'}</p>
            ${rule.suspended ? `<p class="note--caution ed-note">It asks you for now. ${escapeHtml(rule.suspended)} Save your choice again to start it again.</p>` : ''}
            <fieldset class="ed-modes"><legend>When the date comes</legend>
                ${Object.entries(EditionSchedules.MODES).map(([mode, [label, text]]) => `<label class="ed-mode"><input type="radio" name="mode" value="${mode}"${mode === rule.mode ? ' checked' : ''} onchange="EditionSchedules.chosen()">
                    <span><strong>${label}</strong><br>${text()}</span></label>`).join('')}
            </fieldset>
            <fieldset id="ed-auto" class="ed-part" disabled hidden><legend>How far it may go</legend>
                <div class="form-grid">
                    ${field('to', 'Email it to *', 'email', to, 'required')}
                    ${field('cc', 'Copy to', 'text', rule.cc ?? rule.sends_cc)}
                    ${field('max', 'Never more than *', 'number', rule.max_amount || amount, 'class="money" data-field="max_amount" step="any" required')}
                    ${field('until', 'Ask me again after *', 'date', rule.ends_on || r.end_date || year, 'required')}
                    ${field('password', 'Your password *', 'password', '', 'required autocomplete="current-password"')}
                </div>
                <p class="ed-meta">Each one is recorded under your name. A changed schedule, a larger amount or an email that does not go out makes it ask you again.</p>
            </fieldset>
            <p id="ed-error" class="ed-error" role="alert"></p>
            <div class="form-actions ed-actions">
                <button type="button" class="btn btn-secondary" onclick="closeModal()">Cancel</button>
                ${r.is_active ? '<button type="button" class="btn btn-secondary" data-write onclick="EditionSchedules.skip(this)">Skip this one</button>' : ''}
                <button type="submit" class="btn btn-primary" data-write>Save</button>
            </div></form>`);
        EditionSchedules.chosen();
    },

    // a disabled group's fields are neither required nor sent
    chosen() {
        const group = $('#ed-auto');
        group.hidden = group.disabled = $('#ed-schedule').mode.value !== 'auto';
    },

    async save(e) {
        e.preventDefault();
        const { id } = EditionSchedules._open;
        const mode = e.target.mode.value;
        const button = e.target.querySelector('[type="submit"]');
        const value = n => $(`#ed-auto-${n}`).value.trim();
        const body = mode === 'auto'
            ? { mode, max_amount: value('max'), ends_on: value('until'), recipient: value('to'), cc: value('cc'), password: $('#ed-auto-password').value }
            : { mode };
        button.disabled = true;
        try {
            await API.put(`/edition/schedules/${Number(id)}`, body);
        } catch (err) {
            button.disabled = false;
            if (!AmountProblem.show(e.target, err)) $('#ed-error').textContent = err.message;
            return;
        }
        toast(`Saved: ${EditionSchedules.MODES[mode][0]}`);
        await EditionSchedules._again(id);
    },

    async skip(button) {
        const { id, next_due } = EditionSchedules._open;
        if (await EditionSchedules.skipOne(id, next_due, button)) await EditionSchedules._again(id);
    },

    // Asked, then sent. True when it was skipped. The Inbox uses it too.
    async skipOne(id, occurrence, button) {
        if (!confirm(`Skip the ${T('invoice')} of ${formatDate(occurrence)}? It is not made, and the schedule goes on to its next date.`)) return false;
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
