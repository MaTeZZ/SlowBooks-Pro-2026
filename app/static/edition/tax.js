/* Tax season: who files, what is still missing, one tax pack for the
   accountant, or each form line by line to hold beside the government's own.
   Every figure, date and address on these pages is the server's
   (app/edition/tax). Nothing here sends anything to anyone. */

const EditionTax = {
    _year: null,
    _data: null,        // the year as the server has it
    _form: null,        // the form on the page, and its address
    _asked: null,       // the line of a form whose question is open under it
    _skipped: new Set(),
    _sorting: null,     // the vendor whose answer is being changed
    _picked: new Map(), // what is chosen for a vendor and not saved yet
    _sorts: Promise.resolve(),  // the savings of it, one after the other
    _rest: false,       // the owner answers also what the accountant may know
    _first: null,       // the question that somebody asked to see
    _who: false,        // "Who files?" is open to change
    _choice: null,      // the last choice there, and the saving of it
    _saving: Promise.resolve(),
    _busy: false,

    UNKNOWN: 'unknown',
    NONE: 'none',       // of a list to tick: nothing ticked, said on purpose
    PARTS: [
        ['contractors', 'Contractor forms (1099)', 'the 1099s'],
        ['payroll', 'Payroll forms (W-2, 941, 940)', 'the payroll forms'],
    ],
    WHO: [['accountant', 'My accountant', 'Your accountant files'], ['payroll_company', 'A payroll company', 'Your payroll company files'], ['me', 'I do', 'You file']],
    QUARTERS: ['January to March', 'April to June', 'July to September', 'October to December'],

    // ------------------------------------------------------------ the year

    // Until the end of April the year to file is the one that ended.
    season(today = new Date()) {
        return today.getFullYear() - (today.getMonth() < 4 ? 1 : 0);
    },

    _hash(id = '') { return `#/tax-season${id ? `/${id}` : ''}${EditionTax._year === EditionTax.season() ? '' : `?year=${EditionTax._year}`}`; },

    async _load(query) {
        EditionTax._year = Number(query && query.year) || EditionTax.season();
        EditionTax._form = null;
        EditionTax._data = await API.get(`/edition/tax/${EditionTax._year}`);
        return EditionTax._data;
    },

    _day(iso) {
        return iso ? new Date(`${iso.slice(0, 10)}T00:00:00`).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' }) : '';
    },

    _files(who) { return EditionTax.PARTS.filter(([part]) => EditionTax._data.has[part] && EditionTax._data.who_files[part] === who).map(([part]) => part); },
    _parts() { return EditionTax.PARTS.filter(([part]) => EditionTax._data.has[part]); },

    // ------------------------------------------------------------ the page

    async render(query) {
        await EditionTax._load(query);
        EditionTax._skipped.clear();
        EditionTax._who = EditionTax._rest = false;
        EditionTax._first = null;
        return `<div class="page-header page-header--filters"><h2>Tax season</h2>
                <div class="btn-group ed-tools">${EditionTax._yearHtml()}</div></div>
            <div id="tx" class="tx">${EditionTax._html()}</div>`;
    },

    _yearHtml() {
        const last = new Date().getFullYear();
        const years = [...new Set([last, last - 1, EditionTax._year])].sort((a, b) => b - a);
        return `<label class="ed-switch">Tax year <select id="tx-year" data-no-search data-readonly-ok onchange="App.navigate('#/tax-season?year=' + Number(this.value))">${years.map(y =>
            `<option${y === EditionTax._year ? ' selected' : ''}>${y}</option>`).join('')}</select></label>`;
    },

    _html() {
        const d = EditionTax._data;
        if (!d.supported) {
            return `<p class="note--caution ed-note">PraxeumBooks has not checked the tax rules for ${EditionTax._year}, so it shows no dates and no form figures for that year.
                ${EditionTax._year === EditionTax.season() ? '' : `<a href="#/tax-season">Show ${EditionTax.season()}</a>`}</p>`;
        }
        const parts = EditionTax._parts();
        const below = d.below ? `${escapeHtml(d.below)} <a href="${EditionTax._hash('contractors')}">Look at the payments</a>` : '';
        if (!parts.length) {
            return `<div class="empty-state"><p>Your books show nothing to file for ${EditionTax._year}: no payroll, and no contractor who needs a 1099.</p>
                <p>${below || 'Did you pay someone for work? Open them under <a href="#/vendors">Vendors</a> and mark them as a 1099 vendor.'}</p>
                ${below && !d.copy && !App.isLocked() ? '<p class="ed-meta">With tax held back from the pay, a 1099 is due for any amount. <button type="button" class="tx-plain" data-write onclick="EditionTax.heldBack(this)">I held back tax from somebody</button></p>' : ''}</div>`;
        }
        if (d.copy) return EditionTax._copyHtml(parts);
        const chosen = EditionTax._chosen(parts);
        return `<p class="ed-lead">PraxeumBooks files nothing. You or your accountant do.</p>
            ${chosen && !EditionTax._who ? EditionTax._whoLine(parts) : EditionTax._whoHtml(parts)}
            ${chosen ? EditionTax._stepsHtml() : ''}
            ${below ? `<p class="tx-more">${below}</p>` : ''}`;
    },

    // An accountant's copy has the books, and nothing of what the client said
    // on this page: the figures to read, and no questions.
    _copyHtml(parts) {
        const has = part => parts.some(([p]) => p === part);
        const forms = [has('contractors') ? ['contractors', 'Contractors', 'Who was paid what, and what is missing'] : null,
            ...(has('payroll') && App.isAdmin() ? [['w2', 'W-2', 'Person by person'], ...EditionTax.QUARTERS.map((q, i) => [`941-${i + 1}`, `Form 941, ${q}`, '']), ['940', 'Form 940', ''], ['w3', 'W-3', 'All W-2s together']] : [])].filter(Boolean);
        return `<p class="note--plain ed-note">This is an accountant’s copy. What your client answered on this page is not in it: ask your client for the tax pack. Here are the figures as the books have them.</p>
            <ul class="ed-cards">${forms.map(f => EditionTax._cardHtml(...f)).join('')}</ul>`;
    },

    _cardHtml(id, title, words) {
        return `<li class="ed-card"><div class="ed-card__what"><span class="ed-title">${title}</span>${words ? `<div class="ed-meta">${words}</div>` : ''}</div>
            <div class="ed-card__do"><a class="btn btn-secondary" href="${EditionTax._hash(id)}" aria-label="Open ${title}">Open</a></div></li>`;
    },

    // who files the payroll forms is an administrator's to say
    _chosen(parts) { return parts.every(([part]) => EditionTax._data.who_files[part] || (part === 'payroll' && !App.isAdmin())); },

    _whoHtml(parts) {
        return `<section class="tx-who" aria-labelledby="tx-h-who"><h3 id="tx-h-who">Who files?</h3>${parts.map(([part, name]) => {
            const now = EditionTax._data.who_files[part];
            const off = part === 'payroll' && !App.isAdmin() ? ' disabled' : '';
            return `<fieldset data-write${off}><legend>${name}</legend>${EditionTax.WHO.map(([value, label]) =>
                `<label><input type="radio" name="tx-who-${part}" value="${value}" data-write${value === now ? ' checked' : ''} onchange="EditionTax.setWho('${part}', this.value)"> ${label}</label>`).join('')}</fieldset>`;
        }).join('')}
            <p class="ed-meta">${App.isLocked() || !App.isAdmin() ? 'An administrator chooses this.' : 'The page then shows only what is left for you to do. You can change it later.'}</p>
            ${EditionTax._chosen(parts) ? '<button type="button" id="tx-who-done" class="btn btn-secondary" data-write onclick="EditionTax.whoDone()">Continue</button>' : ''}</section>`;
    },

    _whoLine(parts) {
        const open = parts.some(([part]) => !EditionTax._data.who_files[part]) ? 'An administrator says who files the payroll forms.' : '';
        const says = EditionTax.WHO.map(([who, , files]) => {
            const names = parts.filter(([part]) => EditionTax._data.who_files[part] === who).map(([, , name]) => name);
            return names.length ? `<strong>${files}</strong> ${names.join(' and ')}.` : '';
        }).filter(Boolean);
        return `<p id="tx-who-line" class="tx-who-line">${says.join(' ')} ${open} <button type="button" class="btn btn-sm btn-secondary" data-write aria-label="Change who files" onclick="EditionTax.changeWho()">Change</button></p>`;
    },

    // What to do, in order. Only what this company and this choice need.
    _stepsHtml() {
        const d = EditionTax._data;
        const accountant = EditionTax._files('accountant');
        const self = EditionTax._files('me');
        const toGo = d.for_accountant.length;
        const steps = [];
        const first = d.dates.filter(x => x.mine && x.item !== 'pack' && !EditionTax._isForm(x.item));
        if (first.length) steps.push(['tx-dates', 'Do these first', EditionTax._datesHtml(first)]);
        if (d.checklist.length || accountant.length) steps.push(['tx-list', accountant.length ? 'Fill in what your accountant needs' : 'Fill in what is missing', EditionTax._listHtml()]);
        const open = EditionTax._openQuestions().length;
        if (open || toGo || EditionTax._answered().length || (d.asked_on_w2 || []).length) steps.push(['tx-questions', open ? 'Answer a few questions' : 'Your answers', EditionTax._questionsHtml()]);
        if (self.length) steps.push(['tx-forms', 'Copy the figures onto the forms', EditionTax._formsHtml(self)]);
        if (accountant.length) steps.push(['tx-pack', 'Give your accountant the tax pack', EditionTax._packHtml(accountant)]);
        const others = d.dates.filter(x => !x.mine);
        return `${d.warnings.map(w => `<p class="note--caution ed-note">${escapeHtml(w)}</p>`).join('')}
            <ol class="tx-steps">${steps.map(([id, title, html]) => `<li id="${id}"><h3>${title}</h3>${html}</li>`).join('')}</ol>
            ${others.length ? `<details class="tx-fold"><summary>Official dates</summary>${EditionTax._datesHtml(others)}</details>` : ''}
            ${self.length ? EditionTax._calendarHtml() : ''}`;
    },

    _listHtml() {
        const list = EditionTax._data.checklist;
        if (!list.length) return '<p class="tx-ok">Nothing seems to be missing.</p>';
        return `<ul class="ed-cards">${list.map(c => `<li class="ed-card" data-key="${escapeHtml(c.key)}"><div class="ed-card__what">${escapeHtml(c.text)}${c.more ? `<div class="ed-meta">${escapeHtml(c.more)}</div>` : ''}${c.link ? `<div>${EditionTax._linkHtml(c.link)}</div>` : ''}</div>
            <div class="ed-card__do">${EditionTax._goHtml(c)}</div></li>`).join('')}</ul>`;
    },

    // An address of the app, a question of this page, or the window of one
    // employee: that opens also when the page of all employees is switched off.
    _goHtml({ go, text }) {
        const label = `aria-label="Go: ${escapeHtml(text)}"`;
        const [, person] = /^employee:(\d+)$/.exec(go || '') || [];
        if (person) return `<button type="button" class="btn btn-secondary" ${label} onclick="EmployeesPage.showForm(${Number(person)})">Go</button>`;
        const [, key] = /^question:(\w+)$/.exec(go || '') || [];
        if (key) return `<button type="button" class="btn btn-secondary" data-write data-question="${key}" ${label} onclick="EditionTax.toQuestion(this.dataset.question)">Go</button>`;
        return /^#\//.test(go || '') ? `<a class="btn btn-secondary" href="${escapeHtml(go)}" ${label}>Go</a>` : '';
    },

    // ------------------------------------------------------------ questions

    // What a form of one person asks is asked on that form, and what a
    // vendor was paid for beside his payments.
    _openQuestions() {
        const own = { vendor: EditionTax._files('me').includes('contractors'), employee: EditionTax._files('me').includes('payroll') };
        return EditionTax._data.questions.filter(q => EditionTax._isOpen(q) && q.key !== 'sort_1099' && !own[q.about.split(':')[0]]);
    },
    // Every answer can be changed here, also one given on a form.
    _answered() { return EditionTax._data.questions.filter(q => !EditionTax._isOpen(q) && q.key !== 'sort_1099'); },
    _isOpen(q) { return q.value === null || q.value === undefined || q.value === ''; },

    // One at a time; the ones that are answered are folded under it. First
    // what only the owner can know; then the page asks once whether the owner
    // wants to answer also what the accountant may know.
    _questionsHtml() {
        const open = EditionTax._openQuestions();
        const done = EditionTax._answered();
        if (open.length && App.isLocked()) return `<p class="ed-lead">${open.length} open. An administrator or a bookkeeper answers them.</p>`;
        const rest = EditionTax._data.for_accountant;
        const [mine, his] = [false, true].map(may => open.filter(q => q.accountant === may));
        const next = mine.length ? EditionTax._nextHtml(mine) : his.length && !EditionTax._rest ? EditionTax._restHtml(his.length) : his.length ? EditionTax._nextHtml(his, EditionTax._leaveHtml('tx-plain')) : '';
        const over = EditionTax._data.questions.some(q => q.left) ? 'You left the rest to your accountant.' : 'You have answered everything we ask you.';
        const along = rest.length ? `<details class="tx-fold" id="tx-along"><summary>${rest.length === 1 ? '1 question goes' : `${rest.length} questions go`} to your accountant with the tax pack</summary><ul class="tx-list">${rest.map(t => `<li>${escapeHtml(t)}</li>`).join('')}</ul></details>` : '';
        // what is asked on the W-2 of one person is not forgotten here
        const people = EditionTax._data.asked_on_w2 || [];
        const n = people.reduce((sum, p) => sum + p.n, 0);
        const names = people.map(p => `<a href="${EditionTax._hash(`w2-${Number(p.employee_id)}`)}">${escapeHtml(p.name)}</a>`);
        const there = n ? `<p id="tx-on-w2">${next ? 'And ' : ''}${n === 1 ? '1 question is' : `${n} questions are`} asked on the W-2${names.length > 1 ? 's' : ''} of ${names.length > 1 ? `${names.slice(0, -1).join(', ')} and ` : ''}${names[names.length - 1]}.</p>` : '';
        return `${next || (n ? '' : `<p class="tx-ok">${rest.length ? over : 'All answered.'}</p>`) + along}${there}
            ${done.length ? `<details class="tx-fold" id="tx-answered"><summary>Answered (${done.length})</summary><ul class="ed-cards">${done.map(q => `<li class="ed-card" data-about="${escapeHtml(q.about)}" data-key="${escapeHtml(q.key)}">
                <div class="ed-card__what">${escapeHtml(q.text)}<div><strong>${escapeHtml(EditionTax._said(q))}</strong></div></div>
                <div class="ed-card__do"><button type="button" class="btn btn-secondary" data-write aria-label="Change: ${escapeHtml(q.text)}" onclick="EditionTax.reopen(this)">Change</button></div></li>`).join('')}</ul></details>` : ''}`;
    },

    // In front of what the accountant may know.
    _restHtml(n) {
        return `<div class="tx-ask" id="tx-rest"><p>Your accountant may know the ${n === 1 ? 'answer to the last question' : `answers to the last ${n} questions`}, about tax payments and numbers.</p>
            <div class="tx-q__do"><button type="button" class="btn btn-secondary" data-write onclick="EditionTax.answerRest()">Answer ${n === 1 ? 'it' : 'them'}</button>${EditionTax._leaveHtml('btn btn-primary')}</div></div>`;
    },
    _leaveHtml(looks) { return `<button type="button" class="${looks}" data-write onclick="EditionTax.leaveRest(this)">Leave the rest to my accountant</button>`; },

    answerRest() { EditionTax._rest = true; EditionTax._draw('#tx-questions legend'); },
    leaveRest(button) {
        return EditionTax._doing(button, async () => {
            await EditionTax._put([{ about: 'company', key: 'rest_to_accountant', value: 'yes' }]);
            await EditionTax._again('#tx-questions h3');
        });
    },

    // From the list of what is missing to the question about it, open or
    // answered.
    toQuestion(key) {
        const its = q => q.key.split(/[:=]/)[0] === key;
        if (EditionTax._openQuestions().some(its)) {
            EditionTax._first = key;
            EditionTax._draw('#tx-questions legend');
        } else {
            const done = [...$$('#tx-answered [data-key]')].find(li => its(li.dataset));
            if (!done) return;
            $('#tx-answered').open = true;
            EditionTax.reopen(done.querySelector('button'));
        }
        $('#tx-questions').scrollIntoView({ block: 'start' });
    },

    // The first that was not skipped; when all were, from the start again.
    _nextHtml(open, more = '') {
        const wanted = open.find(q => q.key.split(/[:=]/)[0] === EditionTax._first);
        const skipped = q => EditionTax._skipped.has(`${q.about} ${q.key}`);
        if (open.every(skipped)) EditionTax._skipped.clear();
        const skip = open.length > 1 ? '<button type="button" class="tx-plain" data-write onclick="EditionTax.skip(this)">Skip</button>' : '';
        return `<div class="tx-ask"><p class="ed-meta">${open.length === 1 ? 'The last one' : `${open.length} left`}</p>${EditionTax._askHtml(wanted || open.find(q => !skipped(q)), skip + more)}</div>`;
    },

    // the answer in words
    _said(q) {
        if (q.value === EditionTax.UNKNOWN) return q.left ? 'Left to your accountant' : 'I don’t know';
        const name = v => (q.choices.find(([c]) => String(c) === String(v)) || [])[1];
        if (Array.isArray(q.value)) return q.value.map(v => name(v) || (v === EditionTax.NONE ? 'None' : v)).join(', ');
        if (q.kind === 'yesno') return { yes: 'Yes', no: 'No' }[q.value] || q.value;
        if (q.kind === 'payments') return EditionTax._yesNo(q) ? { yes: 'Yes', no: 'No' }[q.value] : 'No, none of it';
        return q.kind === 'money' ? formatCurrency(q.value) : name(q.value) || q.value;
    },

    // One question. Yes and no are one press; the rest is a small form.
    // "I don't know" is an answer: it goes to the accountant as a question.
    _askHtml(q, more = '', id = 'tx-a') {
        const idea = q.value !== null && q.value !== undefined && q.value !== '' && q.value !== EditionTax.UNKNOWN ? q.value : q.suggested;
        const has = idea !== null && idea !== undefined && idea !== '';
        const picked = v => (Array.isArray(idea) ? idea.map(String).includes(String(v)) : has && String(idea) === String(v));
        const unknown = '<button type="button" class="btn btn-secondary" data-write onclick="EditionTax.answer(this, EditionTax.UNKNOWN)">I don’t know</button>';
        const save = '<button type="submit" class="btn btn-primary" data-write>Save</button>';
        const box = type => `<div class="form-group"><label for="${id}">Your answer</label><input ${type} id="${id}" value="${has ? escapeHtml(idea) : ''}"${q.help ? ` aria-describedby="${id}-help"` : ''} data-write></div>`;
        const options = (type, list) => `<div class="tx-options${list.length > 12 ? ' tx-options--long' : ''}">${list.map(([v, words]) => `<label class="ed-mode"><input type="${type}" name="tx-a" value="${escapeHtml(v)}"${picked(v) ? ' checked' : ''} data-write onchange="EditionTax.ticked(this)"> ${escapeHtml(words)}</label>`).join('')}</div>`;
        const [field, buttons] = {
            yesno: () => ['', ['yes', 'no'].map(v => `<button type="button" class="btn ${picked(v) ? 'btn-primary' : 'btn-secondary'}" data-write onclick="EditionTax.answer(this, '${v}')">${v === 'yes' ? 'Yes' : 'No'}</button>`).join('')],
            choice: () => [options('radio', q.choices), save],
            many: () => [options('checkbox', q.choices), save],
            money: () => [box('type="number" class="money" step="any"'), save],
            text: () => [box('type="text" autocomplete="off"'), save],
            payments: () => [EditionTax._paysHtml(q), `${save}${EditionTax._yesNo(q) ? '<button type="button" class="btn btn-secondary" data-write onclick="EditionTax.answer(this, \'yes\')">Yes, all of them</button>' : ''}<button type="button" class="btn btn-secondary" data-write onclick="EditionTax.answer(this, 'no')">No, none of ${q.items.length === 1 ? 'it' : 'them'}</button>`],
        }[q.kind]();
        return `<form class="tx-q" data-enter-submits data-about="${escapeHtml(q.about)}" data-key="${escapeHtml(q.key)}" data-kind="${escapeHtml(q.kind)}"${q.kind === 'money' ? ' data-amount-form' : ''} onsubmit="EditionTax.save(event)">
            <fieldset><legend>${escapeHtml(q.text)}</legend>
            ${q.help ? `<p id="${id}-help" class="ed-meta">${escapeHtml(q.help)}</p>` : ''}
            ${has && q.kind !== 'text' && EditionTax._isOpen(q) ? `<p class="ed-meta">${q.kind === 'yesno' ? `Our proposal: ${picked('yes') ? 'Yes' : 'No'}.` : 'Our proposal is filled in. Change it if it is wrong.'}</p>` : ''}
            ${field}<div class="tx-q__do">${buttons}${unknown}${more}</div></fieldset></form>`;
    },

    // Payments with "Yes" or "No" beside each, not with who got it.
    _yesNo(q) { return q.choices.some(([v]) => v === 'yes'); },

    // Payments that name nobody, each with a place to say who got it. The
    // list of names is made where it is asked for: there can be hundreds of
    // both.
    _paysHtml(q) {
        const row = r => `<li data-pay="${escapeHtml(r.id)}"><div class="ed-card__what">${escapeHtml(r.text || 'No text')}<div class="ed-meta">${formatDate(r.date)}, ${escapeHtml(r.account)}</div></div>
            <strong>${formatCurrency(r.amount)}</strong><div class="tx-pay__who">${r.who || EditionTax._yesNo(q) ? EditionTax._whoSelect(q, r) : `<button type="button" class="btn btn-sm btn-secondary" data-write aria-label="Choose who ${Number(r.amount) < 0 ? 'paid back' : 'got'} ${escapeHtml(r.text)}, ${formatCurrency(r.amount)}" onclick="EditionTax.whoGot(this)">Choose who ${Number(r.amount) < 0 ? 'paid it back' : 'got it'}</button>`}</div></li>`;
        const few = q.items.slice(0, 8);
        const more = q.items.slice(8);
        return `<ul class="tx-pays">${few.map(row).join('')}</ul>${more.length ? `<details class="tx-fold"><summary>Show ${more.length} more</summary><ul class="tx-pays">${more.map(row).join('')}</ul></details>` : ''}`;
    },

    _whoSelect(q, r) {
        const names = EditionTax._yesNo(q) ? q.choices : [...q.choices, ['no', 'Nobody who needs a 1099']];
        return `<select data-no-search data-write aria-label="${EditionTax._yesNo(q) ? 'Yes or no for' : 'Who got'} ${escapeHtml(r.text)}, ${formatCurrency(r.amount)}"><option value="">Choose...</option>${names.map(([v, name]) => `<option value="${escapeHtml(v)}"${v === r.who ? ' selected' : ''}>${escapeHtml(name)}</option>`).join('')}</select>`;
    },

    whoGot(button) {
        const { about, key } = button.closest('form').dataset;
        const id = button.closest('[data-pay]').dataset.pay;
        const q = EditionTax._data.questions.find(x => x.about === about && x.key === key);
        const place = button.parentElement;
        place.innerHTML = EditionTax._whoSelect(q, q.items.find(r => r.id === id));
        EditionTax._focus(place.firstElementChild);
    },

    // "None" and a tick beside it cannot both be meant
    ticked(box) {
        if (box.type !== 'checkbox' || !box.checked) return;
        for (const other of box.closest('form').querySelectorAll('[name="tx-a"]')) {
            if (other !== box && (other.value === EditionTax.NONE) !== (box.value === EditionTax.NONE)) other.checked = false;
        }
    },

    save(e) {
        e.preventDefault();
        const form = e.target;
        const { kind } = form.dataset;
        const picks = [...form.querySelectorAll('[name="tx-a"]:checked')].map(b => b.value);
        const typed = form.querySelector('.form-group input');
        // nothing ticked says "none", unless that is a box of its own
        const own = form.querySelector(`[name="tx-a"][value="${EditionTax.NONE}"]`);
        const got = [...form.querySelectorAll('[data-pay] select')].filter(s => s.value).map(s => `${s.closest('[data-pay]').dataset.pay}=${s.value}`);
        if (kind === 'payments' && !got.length) { toast(form.querySelector('[data-pay] option[value="yes"]') ? 'Choose Yes or No beside a payment first, or press “Yes, all of them” or “No, none of them”.' : 'Choose who got a payment first, or press “No, none of them”.', 'error'); return null; }
        const value = kind === 'payments' ? got : kind === 'many' ? (picks.length ? picks : own ? '' : [EditionTax.NONE]) : kind === 'choice' ? picks[0] : typed.value.trim();
        if (value === undefined || value === '') { toast('Choose or type an answer, or press “I don’t know”.', 'error'); return null; }
        return EditionTax.answer(form.querySelector('[type="submit"]'), value);
    },

    async answer(button, value) {
        const { about, key } = button.closest('[data-key]').dataset;
        EditionTax._first = null;
        await EditionTax._doing(button, async () => {
            const old = await EditionTax._putOrOld([{ about, key, value }]);
            await (EditionTax._form ? EditionTax._formAgain() : EditionTax._again('#tx-questions legend, #tx-questions h3'));
            if (old) toast('The books or the answers changed since this page was loaded. Here are the questions as they are now.', 'error');
        });
    },

    async _put(answers) {
        await API.put(`/edition/tax/${EditionTax._year}/answers`, { answers }, { readOnly: true });
        EditionInbox.count();  // who files, and how often, decides what is due
    },

    // Another window may have answered it, or changed the books: true when the
    // question is not asked any more, and the page has to be read again.
    async _putOrOld(answers) {
        try { await EditionTax._put(answers); } catch (err) {
            if (err.status !== 404) throw err;
            return true;
        }
        return false;
    },

    // The only way in for a business whose contractors all got too little.
    heldBack(button) {
        return EditionTax._doing(button, async () => {
            await EditionTax._put([{ about: 'company', key: 'withheld_24', value: 'yes' }]);
            await EditionTax._again('#tx input, #tx h3');
        });
    },

    skip(button) {
        const { about, key } = button.closest('form').dataset;
        EditionTax._skipped.add(`${about} ${key}`);
        EditionTax._first = null;
        if (!EditionTax._form) { EditionTax._draw('#tx-questions legend'); return; }
        EditionTax._drawForm();
        EditionTax._focus($('#tx .tx-ask legend'));
    },

    // an answer to change stands where the open question stood
    reopen(button) {
        const li = button.closest('[data-key]');
        const q = EditionTax._data.questions.find(x => x.about === li.dataset.about && x.key === li.dataset.key);
        li.innerHTML = EditionTax._askHtml(q);
        EditionTax._focus(li.querySelector('input, button'));
    },

    // An arrow key chooses the next one at once. So the choices stay until
    // "Continue", and of several quick choices the last one counts.
    async setWho(part, value) {
        EditionTax._who = true;
        const mine = EditionTax._choice = { part };
        EditionTax._saving = EditionTax._saving.catch(() => {}).then(() => EditionTax._put([{ about: 'company', key: `who_files_${part}`, value }]));
        try {
            await EditionTax._saving;
            if (EditionTax._choice !== mine) return;
            const data = await API.get(`/edition/tax/${EditionTax._year}`);
            if (EditionTax._choice !== mine) return;
            EditionTax._data = data;
        } catch (err) { toast(err.message, 'error'); if (EditionTax._choice !== mine) return; }
        const inside = document.activeElement && document.activeElement.closest('.tx-who');
        EditionTax._draw(inside || document.activeElement === document.body ? `#tx [name="tx-who-${part}"]:checked` : null);
    },

    changeWho() { EditionTax._who = true; EditionTax._draw('#tx .tx-who input:checked'); },
    whoDone() { EditionTax._who = false; EditionTax._draw('#tx-who-line button'); },

    // ------------------------------------------------------------ dates

    // a form, not a sign-up, an order or a payment
    _isForm(item) { return ['941', '940', '944', '945', 'w2', 'nec', 'misc'].includes(String(item).split(':')[0]); },

    // the address of the screen that belongs to a date, if there is one
    _screen(item) {
        const [form, period] = String(item).split(':');
        if (form === 'nec' || form === 'misc') return 'contractors';
        if (form === '941' && period) return `941-${period.replace(/\D/g, '')}`;
        return ['940', 'w2', 'w3'].includes(form) ? form : '';
    },

    _datesHtml(dates) { return `<ul class="ed-cards">${dates.map(EditionTax._dateHtml).join('')}</ul>`; },

    _calendarHtml() { return `<p class="tx-more"><a href="/api/edition/tax/${EditionTax._year}/dates.ics" target="_blank" rel="noopener">Put these dates in my calendar</a></p>`; },

    // A form opens and is called filed on its own page; the rest is done
    // with one press here.
    _dateHtml(d) {
        const done = ['filed', 'handed', 'not_needed'].includes(d.state);
        const title = escapeHtml(d.title);
        const screen = EditionTax._screen(d.item);
        const when = done ? `<span class="badge badge-paid">Done</span>`
            : d.safer ? `<strong>${EditionTax._day(d.safer)}</strong><span class="ed-meta">at the latest ${EditionTax._day(d.date)}</span>` : `<strong>${EditionTax._day(d.date)}</strong>`;
        const button = screen ? (screen === 'contractors' || App.isAdmin() ? `<a class="btn btn-secondary" href="${EditionTax._hash(screen)}" aria-label="Open ${title}">Open</a>` : '')
            : !d.mine || (d.admin && !App.isAdmin()) ? '' : done ? `<button type="button" class="btn btn-secondary" data-write aria-label="Not done yet: ${title}" onclick="EditionTax.unmark(this)">Undo</button>`
            : `<button type="button" class="btn btn-secondary" data-write aria-label="Done: ${title}" onclick="EditionTax.done(this)">Done</button>`;
        return `<li class="ed-card tx-date${d.late && !done ? ' ed-card--look' : ''}" data-item="${escapeHtml(d.item)}">
            <div class="tx-date__day">${when}</div>
            <div class="ed-card__what"><span class="ed-title">${title}</span>${d.for_whom ? ` <span>${escapeHtml(d.for_whom)}</span>` : ''}
                ${d.late && !done ? '<div class="ed-why">This day has passed. Do it as soon as you can.</div>' : ''}
                ${done || !d.more ? '' : `<div class="ed-meta">${escapeHtml(d.more)}</div>`}
                ${done || !d.link ? '' : `<div>${EditionTax._linkHtml(d.link)}</div>`}</div>
            <div class="ed-card__do">${button}</div></li>`;
    },

    // an address the server gave: only a page on the web
    _linkHtml(link) {
        return link && /^https:\/\//.test(link.url || '') ? `<a href="${escapeHtml(link.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(link.text)}</a>` : '';
    },

    async _mark(item, state, more = {}) {
        await API.post(`/edition/tax/${EditionTax._year}/marks`, { item, state, ...more }, { readOnly: true });
        EditionInbox.count();
    },

    done(button) { return EditionTax._press(button, 'filed'); },
    unmark(button) { return EditionTax._press(button, 'open'); },

    _press(button, state) {
        const { item } = button.closest('[data-item]').dataset;
        return EditionTax._doing(button, async () => {
            await EditionTax._mark(item, state);
            await EditionTax._marked(item);
        });
    },

    // ------------------------------------------------------------ the forms

    _formsHtml(parts) {
        const dates = EditionTax._data.dates.filter(d => d.mine && EditionTax._isForm(d.item));
        const quarters = [1, 2, 3, 4].filter(n => !dates.some(d => d.item === `941:Q${n}`));
        if (!parts.includes('payroll') || !App.isAdmin()) return `${EditionTax._datesHtml(dates)}${parts.includes('payroll') ? '<p class="tx-more">Only an administrator sees the payroll figures.</p>' : ''}`;
        return `${EditionTax._datesHtml(dates)}<details class="tx-fold"><summary>Other payroll forms</summary><ul class="ed-cards">${quarters.map(n => EditionTax._cardHtml(`941-${n}`, `Form 941, ${EditionTax.QUARTERS[n - 1]}`, 'It was due after the quarter')).join('')}
            ${EditionTax._cardHtml('w3', 'W-3', 'Only when you mail the W-2s on paper')}</ul></details>`;
    },

    // ------------------------------------------------------------ the pack

    _packHtml(parts) {
        if (!App.isAdmin() && !parts.includes('contractors')) return '<p class="ed-lead">It holds the payroll figures, so an administrator makes it.</p>';
        const mark = (EditionTax._data.marks || {}).pack;
        const handed = mark && mark.state === 'handed';
        const look = [parts.includes('contractors') ? `<a href="${EditionTax._hash('contractors')}">Contractors</a>` : '',
            ...(parts.includes('payroll') && App.isAdmin() ? [['w2', 'W-2'], ['941-4', '941'], ['940', '940']].map(([id, name]) => `<a href="${EditionTax._hash(id)}">${name}</a>`) : [])].filter(Boolean);
        const by = EditionTax._data.dates.find(d => d.item === 'pack');
        return `<p class="ed-lead">It is one file with the figures, the payments behind them and what is still open. You need not finish everything above first.</p>
            ${EditionTax._data.not_over ? `<p class="note--caution ed-note">The year is not over yet. A pack made now is good for a first look. Make a new one after December 31, ${EditionTax._year}.</p>` : ''}
            ${by && !handed ? `<p>Best by <strong>${EditionTax._day(by.date)}</strong>. That is our advice, not a law.</p>` : ''}
            <div class="tx-q__do"><button type="button" id="tx-make" class="btn btn-primary" data-write onclick="EditionTax.packDialog()">Make the tax pack</button>
            ${EditionTax._handHtml(mark)}</div>
            ${EditionTax._givenHtml(mark, parts)}
            ${look.length ? `<p class="tx-more">Look at the figures first: ${look.join(', ')}</p>` : ''}`;
    },

    // Once a pack is made, and again after each new one: what the accountant
    // has are the figures of the pack that was given.
    _handHtml(mark) {
        const made = mark && mark.made;
        if (!made) return '';
        const again = Object.keys(mark.parts).length;
        return `<button type="button" id="tx-handed" class="btn btn-secondary" data-write onclick="EditionTax.handed(this)">I have given ${again ? 'the new one' : 'it'} to my accountant</button>`;
    },

    _givenHtml(mark, parts) {
        if (!mark) return '';
        const { made } = mark;
        const given = parts.filter(p => mark.parts[p]);
        const one = p => `on ${EditionTax._day(mark.parts[p].at)}${mark.parts[p].by ? ` by ${escapeHtml(mark.parts[p].by)}` : ''}`;
        const names = { contractors: 'The contractor part', payroll: 'The payroll part' };
        // both parts went out at once, or there is only one: one sentence
        const whole = given.length === parts.length && given.every(p => mark.parts[p].at === mark.parts[given[0]].at);
        const words = !given.length ? '' : whole ? `Given to your accountant ${one(given[0])}.`
            : parts.map(p => (mark.parts[p] ? `${names[p]} was given ${one(p)}.` : `${names[p]} was not.${p === 'payroll' && !App.isAdmin() ? ' An administrator makes that pack.' : ''}`)).join(' ');
        return `${made ? `<p>Made on ${EditionTax._day(made.at)}.${made.changed ? ' <strong>The books changed since. Make a new one before you give it to anybody.</strong>' : ''}</p>` : ''}
            ${words ? `<p id="tx-given"><span class="tx-ok">${words}</span> ${App.isAdmin() || mark.parts.contractors ? '<button type="button" class="tx-plain" data-write aria-label="Undo: given to my accountant" onclick="EditionTax.notHanded(this)">Undo</button>' : ''}</p>` : ''}`;
    },

    packDialog() {
        const has = EditionTax._parts().map(([part]) => part);
        const payroll = has.includes('payroll') && App.isAdmin();
        const forms = [has.includes('contractors') ? 'the 1099s' : '', payroll ? 'the payroll forms' : ''].filter(Boolean).join(' and ');
        openModal('Make the tax pack', `<form id="tx-pack-form" class="ed-item" data-enter-submits onsubmit="EditionTax.makePack(event)">
            <p class="ed-part">It holds the figures for ${forms}${has.includes('contractors') ? ', every payment to a contractor' : ''}, and a first page that says what is still open. The forms themselves are not in it: your accountant fills them in.</p>
            ${has.includes('payroll') && !payroll ? '<p class="ed-part"><strong>The payroll part is not in it.</strong> An administrator has to make that pack.</p>' : ''}
            <label class="ed-mode"><input type="checkbox" id="tx-books" checked> <span>Put the year’s books in too<br><span class="ed-meta">Profit and loss, balance sheet, general ledger and bank reconciliations</span></span></label>
            ${App.isAdmin() ? `<label class="ed-mode"><input type="checkbox" id="tx-tins" onchange="EditionTax.askPassword(this.checked)"> <span>Show the whole tax ID of each contractor<br><span class="ed-meta">Otherwise the last four digits. Social Security numbers of employees are never in it: give those to your accountant yourself.</span></span></label>
            <div class="form-group" id="tx-password-row" hidden><label for="tx-password">Your password</label><input type="password" id="tx-password" autocomplete="current-password"></div>` : ''}
            <p id="tx-error" class="ed-error" role="alert"></p>
            <div class="form-actions"><button type="button" class="btn btn-secondary" onclick="closeModal()">Cancel</button>
                <button type="submit" class="btn btn-primary">Make it</button></div></form>`);
    },

    askPassword(on) {
        $('#tx-password-row').hidden = !on;
        if (on) $('#tx-password').focus();
    },

    async makePack(e) {
        e.preventDefault();
        const full = !!$('#tx-tins') && $('#tx-tins').checked;
        const body = { full_tins: full, books: $('#tx-books').checked, ...(full ? { password: $('#tx-password').value } : {}) };
        const button = e.target.querySelector('[type="submit"]');
        $('#tx-error').textContent = '';
        if (full && !body.password) { $('#tx-error').textContent = 'Enter your password.'; $('#tx-password').focus(); return; }
        await EditionTax._doing(button, async () => {
            try {
                const { blob, name } = await EditionTax._fetchPack(body);
                await EditionTax._saveFile(blob, name);
            } catch (err) { $('#tx-error').textContent = err.message; return; }
            closeModal();
            await EditionTax._again('#tx-handed');
        });
    },

    // Asked for with the desktop header: the desktop window takes an
    // "attachment" answer to a page's own fetch() and never hands it back.
    async _fetchPack(body) {
        let res;
        try {
            res = await fetch(`/api/edition/tax/${EditionTax._year}/pack`, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-PraxeumBooks-Desktop': '1' }, body: JSON.stringify(body) });
        } catch (err) {
            throw new Error('PraxeumBooks stopped answering. Start it again, then make the pack again.');
        }
        if (res.status === 401 && window.PraxeumBooksAuth) window.PraxeumBooksAuth.promptAuth();
        if (!res.ok) throw new Error(await API.responseError(res, 'The tax pack could not be made'));
        const named = /filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/.exec(res.headers.get('Content-Disposition') || '') || [];
        return { blob: await res.blob(), name: named[1] ? decodeURIComponent(named[1]) : named[2] || `Tax pack ${EditionTax._year}.zip` };
    },

    async _saveFile(blob, name) {
        const desktop = window.PraxeumBooksDesktop;
        if (desktop && await desktop.saveFile(blob, name)) return;
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = name;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 30000);
        toast(`Saved ${name}`);
    },

    handed(button) {
        return EditionTax._doing(button, async () => {
            await EditionTax._mark('pack', 'handed');
            await EditionTax._again('#tx-make');
        });
    },

    notHanded(button) {
        return EditionTax._doing(button, async () => {
            await EditionTax._mark('pack', 'open');
            await EditionTax._again('#tx-handed, #tx-make');
        });
    },

    // ------------------------------------------------------- one form's page

    // "941-4", "w2", "w2-1", "nec-12", "contractors"
    async renderScreen(id, query) {
        await EditionTax._load(query);
        const back = `<p class="tx-back"><a href="${EditionTax._hash()}">Back to Tax season</a></p>`;
        const page = (title, html) => `<div class="page-header"><h2>${title}</h2></div>${back}<div id="tx" class="tx">${html}</div>`;
        if (!EditionTax._data.supported) return page('Tax season', EditionTax._html());
        const [form, which] = id.split('-');
        if (form === 'contractors') {
            const found = await API.get(`/edition/tax/${EditionTax._year}/contractors`);
            Object.assign(EditionTax, { _people: found.people, _w9: found.w9 });
            EditionTax._sorting = null;
            EditionTax._picked.clear();
            return page(`Contractors ${EditionTax._year}`, `<div id="tx-people">${EditionTax._peopleHtml()}</div>${EditionTax._coverHtml()}${EditionTax._allFiledHtml('contractors')}`);
        }
        const asks = { 941: `?period=Q${Number(which) || 4}`, 1096: `?period=${encodeURIComponent(which || 'nec')}` }[form] || (which ? `?who=${Number(which)}` : '');
        const address = `/edition/tax/${EditionTax._year}/forms/${encodeURIComponent(form)}${asks}`;
        const data = await API.get(address);
        if (data.people) return page(`W-2 ${EditionTax._year}`, EditionTax._staffHtml(data.people) + EditionTax._allFiledHtml('w2'));
        // one person's form: the list it was opened from says what is filed
        const list = { w2: 'w2', nec: 'contractors', misc: 'contractors', 1096: 'contractors' }[form];
        EditionTax._form = { path: address, data, list };
        EditionTax._asked = null;
        return `<div class="page-header"><h2>${escapeHtml(data.title)}</h2></div>
            <p class="tx-back"><a href="${EditionTax._hash(list)}">${list === 'w2' ? 'Back to the list of people' : list ? 'Back to the contractors' : 'Back to Tax season'}</a></p>
            <div id="tx" class="tx">${EditionTax._formHtml()}</div>`;
    },

    _staffHtml(people) {
        const open = Object.fromEntries((EditionTax._data.asked_on_w2 || []).map(p => [p.employee_id, p.n]));
        const asks = n => (n ? `<div class="ed-why">${n === 1 ? 'One question is' : `${n} questions are`} open.</div>` : '');
        return `${EditionTax._files('me').includes('payroll') ? '<p class="ed-lead">Open each person and copy the boxes.</p>' : ''}<ul class="ed-cards">${people.map(p => `<li class="ed-card${p.missing.length || open[p.employee_id] ? ' ed-card--look' : ''}">
            <div class="ed-card__what"><span class="ed-title">${escapeHtml(p.name)}</span>${asks(open[p.employee_id])}${p.missing.map(m => `<div class="ed-why">${escapeHtml(m)}</div>`).join('')}</div>
            <div class="ed-card__do"><a class="btn btn-secondary" href="${EditionTax._hash(`w2-${Number(p.employee_id)}`)}" aria-label="Open the W-2 of ${escapeHtml(p.name)}">Open</a></div></li>`).join('')}</ul>`;
    },

    // whether this form is the person's own to file
    _mine() { return EditionTax._whose() === 'me'; },
    _whose() { return EditionTax._data.who_files[['nec', 'misc', '1096'].includes(EditionTax._form.data.form) ? 'contractors' : 'payroll']; },

    // What this form asks. When somebody else files it, only what the page
    // asks too: the rest is not the owner's to know.
    _formQuestions() {
        const its = EditionTax._form.data.questions || [];
        const page = EditionTax._data.questions.map(q => `${q.about} ${q.key}`);
        return EditionTax._mine() ? its : its.filter(q => page.includes(`${q.about} ${q.key}`));
    },

    _formHtml() {
        const f = EditionTax._form.data;
        const mine = EditionTax._mine();
        const shown = f.lines.filter(l => l.state !== 'blank');
        const empty = f.lines.filter(l => l.state === 'blank');
        const open = App.isLocked() ? [] : EditionTax._formQuestions().filter(EditionTax._isOpen);
        const links = (f.links || []).map(EditionTax._linkHtml).filter(Boolean);
        const loud = f.checks.filter(([level]) => level !== 'ok');
        const quiet = f.checks.filter(([level]) => level === 'ok');
        let part = '';
        const rows = shown.map(l => {
            const head = l.part && l.part !== part ? `<tr class="tx-part"><th scope="rowgroup" colspan="4">${escapeHtml(l.part)}</th></tr>` : '';
            part = l.part || part;
            return head + EditionTax._rowHtml(l);
        }).join('');
        const fold = (title, list) => (list.length ? `<details class="tx-fold"><summary>${title}</summary><ul class="tx-list">${list.map(html => `<li>${html}</li>`).join('')}</ul></details>` : '');
        const quarter = /^Q[1-4]$/.test(f.period || '') ? `For ${EditionTax.QUARTERS[f.period[1] - 1]} ${f.year}. ` : '';
        const lead = EditionTax._data.copy ? 'These are the figures as the books have them. What your client answered is not in this copy.' : {
            me: 'Hold this page beside the form and copy each value onto the line with the same number.',
            payroll_company: 'You need not copy this. Compare it with the copy that your payroll company gives you.',
        }[EditionTax._whose()] || 'You need not copy this. It goes into the tax pack, with what is still open.';
        const unasked = shown.some(EditionTax._unasked) ? '<p id="tx-unasked">Tips, family, sick pay and pay from outside PraxeumBooks are not looked at here. Your payroll company has them.</p>' : '';
        return `<p class="ed-lead">${lead}</p>${unasked}
            <p>${quarter}Edition of the form: ${escapeHtml(f.edition)}.</p>
            ${mine && links.length ? `<p class="tx-links">${links.join('')}</p>` : ''}
            ${loud.map(([level, text]) => `<p class="${level === 'stop' ? 'note--alert' : 'note--caution'} ed-note">${escapeHtml(text)}</p>`).join('')}
            ${EditionTax._changedHtml(f)}
            ${open.length ? `<section class="tx-first"><h3>${open.length === 1 ? 'One question first' : 'A few questions first'}</h3><p class="ed-lead">Then the figures marked “not final” are settled.</p>${EditionTax._nextHtml(open)}</section>` : ''}
            <div class="tx-sheet"><table><caption class="visually-hidden">${escapeHtml(f.title)}, line by line</caption>
                <thead><tr><th scope="col">${EditionTax._numbered(f.form)}</th><th scope="col">What the form says</th><th scope="col" class="tx-value">Value</th><th scope="col"><span class="visually-hidden">Actions</span></th></tr></thead><tbody>${rows}</tbody></table></div>
            ${fold(`${empty.length} ${empty.length === 1 ? 'line stays' : 'lines stay'} empty`, empty.map(l => `<strong>${escapeHtml(EditionTax._number(l))}</strong> ${escapeHtml(l.label)}${l.note ? `. <span class="ed-meta">${escapeHtml(l.note)}</span>` : ''}`))}
            ${EditionTax._daysHtml(f)}
            ${fold('Why the Tax Forms page shows other figures', f.differs.map(([n, v, why]) => `<strong>${escapeHtml(n)}</strong>${v ? ` There: ${escapeHtml(EditionTax._shown(v))}.` : ''} ${escapeHtml(why)}`))}
            ${fold(`What was checked (${quiet.length})`, quiet.map(([, text]) => escapeHtml(text)))}
            ${mine && !EditionTax._form.list ? EditionTax._filedHtml(f) : ''}`;
    },

    // A line that waits for an answer which only the payroll company is asked
    // for: said once on top, and not on every line.
    _unasked(l) { return !!l.key && EditionTax._whose() === 'payroll_company' && !EditionTax._question(l); },

    // the 94x have lines, the others boxes
    _numbered(form) { return form.startsWith('94') ? 'Line' : 'Box'; },

    // the number printed on the form: "5a" of "5a.1", none for "Address.city"
    _number(l) { return (/^(\d+[a-z]?|[a-z])(?=\.|$)/.exec(l.line) || [''])[0]; },

    // 28450.00 is read as 28,450.00 and copied as it is
    _shown(value) { return /^-?\d+\.\d\d$/.test(value) ? value.replace(/\B(?=(\d{3})+\.)/g, ',') : value; },

    // a line is known by its words too: name and address have no number
    _rowId(l) { return [l.part, l.line, l.label].join('|'); },
    _row(id) { return $(`#tx tr[data-row="${CSS.escape(id)}"]`); },

    _rowHtml(l) {
        const id = EditionTax._rowId(l);
        const open = EditionTax._asked === id;
        const q = l.key && EditionTax._question(l);
        const number = EditionTax._number(l);
        const name = escapeHtml(number ? `line ${number}, ${l.label}` : l.label);
        const missing = l.state === 'ask';
        const unasked = EditionTax._unasked(l);
        // A figure that hangs on an answer is not one to copy yet. Why, the
        // question above says once for all of them.
        const waits = l.state === 'proposal' && q && EditionTax._isOpen(q);
        const tick = l.value === 'X';
        // the number and the address of an employee are on the employee's page
        const [, person] = (missing && !q && /^[af](\.|$)/.test(l.line) && /\/w2\?who=(\d+)$/.exec(EditionTax._form.path)) || [];
        const value = missing ? `<span class="tx-open">${q ? 'Not answered' : person && l.line === 'a' ? 'Not shown here' : 'Still open'}</span>` : tick ? 'Tick this box' : escapeHtml(EditionTax._shown(l.value));
        const copy = missing || tick || waits ? '' : `<button type="button" class="btn btn-sm btn-secondary" data-readonly-ok data-copy="${escapeHtml(l.value)}" aria-label="Copy ${name}" onclick="EditionTax.copy(this)">Copy</button>`;
        const ask = !q || waits ? '' : `<button type="button" class="btn btn-sm ${missing ? 'btn-primary' : 'btn-secondary'}" data-write data-ask aria-expanded="${open}" aria-label="${missing ? 'Answer for' : 'Change'} ${name}" onclick="EditionTax.ask(this)">${missing ? 'Answer' : 'Change'}</button>`;
        const look = person ? `<button type="button" class="btn btn-sm btn-secondary" aria-label="Open the employee for ${name}" onclick="EmployeesPage.showForm(${Number(person)})">Employee</button>` : '';
        return `<tr data-row="${escapeHtml(id)}" data-state="${escapeHtml(l.state)}">
            <th scope="row">${escapeHtml(number)}</th>
            <td>${escapeHtml(l.label)}${l.state === 'proposal' && !waits && !unasked ? '<div class="ed-why">Our proposal. Please check it.</div>' : ''}${l.note && !unasked && !(waits && !App.isLocked()) ? `<div class="ed-meta">${escapeHtml(l.note)}</div>` : ''}</td>
            <td class="tx-value"><span>${value}</span>${waits ? '<div class="ed-why">Not final</div>' : ''}</td><td class="tx-do">${copy}${ask}${look}</td></tr>
            ${open ? `<tr class="tx-answer"><td colspan="4">${EditionTax._askHtml(q, '<button type="button" class="tx-plain" onclick="EditionTax.ask(null)">Not now</button>', 'tx-b')}</td></tr>` : ''}`;
    },

    _question(l) {
        const same = q => q.key === l.key && q.about === l.about;
        return EditionTax._formQuestions().find(same);
    },

    _daysHtml({ days = [], lines }) {
        if (!days.length || lines.some(l => /^Schedule B/.test(l.part))) return '';
        return `<details class="tx-fold"><summary>Schedule B: the tax by payday</summary><p class="ed-meta">Only if you must pay the IRS within days of each payday.</p>
            <table class="tx-days"><thead><tr><th scope="col">Payday</th><th scope="col" class="tx-value">Tax</th></tr></thead><tbody>${days.map(([day, sum]) => `<tr><td>${EditionTax._day(day)}</td><td class="tx-value">${escapeHtml(EditionTax._shown(sum))}</td></tr>`).join('')}</tbody></table></details>`;
    },

    // On paper, one cover sheet goes with each kind of 1099.
    _coverHtml() {
        if (!EditionTax._files('me').includes('contractors')) return '';
        if (EditionTax._data.online_only) return '<p class="tx-more">You have too many forms for paper: they are all sent online, and no Form 1096 goes with them.</p>';
        const kinds = ['nec', 'misc'].filter(k => EditionTax._people.some(p => p.needed && String(p.box).startsWith(`${k}:`)));
        return kinds.length ? `<p class="tx-more">Sending them on paper? Then Form 1096 goes on top: ${kinds.map(k => `<a href="${EditionTax._hash(`1096-${k}`)}">for the 1099-${k.toUpperCase()}</a>`).join(', ')}.</p>` : '';
    },

    // under a list of people: all of their forms are filed at once
    _allFiledHtml(screen) {
        if (!EditionTax._files('me').includes(screen === 'w2' ? 'payroll' : 'contractors')) return '';
        return EditionTax._data.dates.filter(d => EditionTax._screen(d.item) === screen).map(d => EditionTax._filedHtml(d, d.title)).join('');
    },

    // what is different from the day it was filed or handed over
    _changedHtml({ mark, lines, form }) {
        const changed = (mark && mark.changed) || [];
        if (!changed.length) return '';
        const name = id => {
            const l = lines.find(x => x.line === id);
            const number = l && EditionTax._number(l);
            return !l ? id : number ? `${EditionTax._numbered(form)} ${number}, ${l.label}` : l.label;
        };
        return `<div class="note--caution ed-note"><strong>The books changed after you filed this.</strong><ul class="tx-list">${changed.map(c =>
            `<li>${escapeHtml(name(c.line))}: ${escapeHtml(EditionTax._shown(c.before || 'empty'))} then, ${escapeHtml(EditionTax._shown(c.now || 'empty'))} now</li>`).join('')}</ul></div>`;
    },

    _filedHtml({ item, mark }, title = 'this') {
        if (!item) return '';
        const name = escapeHtml(title);
        if (mark && mark.state === 'filed') {
            return `<p class="tx-filed" data-item="${escapeHtml(item)}"><span><span class="badge badge-paid">${item.endsWith(':copies') ? 'Sent' : 'Filed'}</span> ${title === 'this' ? '' : `${name} `}${EditionTax._day(mark.at)}${mark.note ? `, confirmation ${escapeHtml(mark.note)}` : ''}</span>
                <button type="button" class="btn btn-sm btn-secondary" data-write aria-label="Not filed yet: ${name}" onclick="EditionTax.unmark(this)">Undo</button></p>`;
        }
        const id = `tx-number-${escapeHtml(item).replace(/\W/g, '-')}`;
        return `<form class="tx-filed" data-enter-submits data-write data-item="${escapeHtml(item)}" onsubmit="EditionTax.filed(event)">
            ${item.endsWith(':copies') ? '' : `<div class="form-group"><label for="${id}">Confirmation number, if you got one</label><input type="text" id="${id}" autocomplete="off" maxlength="200" data-write></div>`}
            <button type="submit" class="btn btn-primary" data-write>I have ${item.endsWith(':copies') ? 'sent' : 'filed'} ${name}</button></form>`;
    },

    filed(e) {
        e.preventDefault();
        const { item } = e.target.dataset;
        const typed = e.target.querySelector('input');
        const note = (typed && typed.value.trim()) || null;
        return EditionTax._doing(e.target.querySelector('[type="submit"]'), async () => {
            await EditionTax._mark(item, 'filed', { note });
            await EditionTax._marked(item);
        });
    },

    // The page a form was marked on, drawn again.
    async _marked(item) {
        await App.navigate(location.hash);
        EditionTax._focus($(`#tx [data-item="${CSS.escape(item)}"] :is(a, button)`));
    },

    async copy(button) {
        const row = button.closest('tr');
        const [, line, label] = row.dataset.row.split('|');
        const number = EditionTax._number({ line });
        if (!await copyToClipboard(button.dataset.copy, number ? `Line ${number}` : label, row.querySelector('.tx-value span'))) return;
        EditionTax._showCopied(button);
    },

    _showCopied(button) {
        button.closest('tr').classList.add('tx-copied');
        button.textContent = 'Copied';
    },

    // Opens the question of a line under it, or puts it away.
    ask(button) {
        const last = EditionTax._asked;
        const now = button && button.closest('tr').dataset.row;
        EditionTax._asked = now && now !== last ? now : null;
        EditionTax._drawForm();
        EditionTax._focus(EditionTax._asked ? $('.tx-answer input, .tx-answer button') : EditionTax._row(now || last).querySelector('[data-ask]'));
    },

    // Drawn again in place: what was copied stays marked, unless its value
    // is another one now.
    _drawForm() {
        const copied = [...$$('#tx .tx-copied')].map(tr => [tr.dataset.row, tr.querySelector('[data-copy]').dataset.copy].join());
        $('#tx').innerHTML = EditionTax._formHtml();
        for (const button of $$('#tx [data-copy]')) {
            if (copied.includes([button.closest('tr').dataset.row, button.dataset.copy].join())) EditionTax._showCopied(button);
        }
    },

    async _formAgain() {
        const row = EditionTax._asked;
        const { path, list } = EditionTax._form;
        const [form, data] = await Promise.all([API.get(path), API.get(`/edition/tax/${EditionTax._year}`)]);
        if (!EditionTax._form || EditionTax._form.path !== path || !$('.tx-sheet')) return;
        Object.assign(EditionTax, { _form: { path, data: form, list }, _data: data, _asked: null });
        EditionTax._drawForm();
        // the line that was asked about, else the next question
        EditionTax._focus((row && EditionTax._row(row) && EditionTax._row(row).querySelector('button')) || $('#tx .tx-ask legend') || $('.tx-sheet button'));
    },

    // ------------------------------------------------------------ contractors

    _peopleHtml() {
        const all = EditionTax._people;
        if (!all.length) return `<div class="empty-state"><p>Your books show no contractor for ${EditionTax._year}.</p></div>`;
        const ask = all.filter(p => EditionTax._sortQuestion(p) && (!p.answer || p.vendor_id === EditionTax._sorting));
        // an accountant's copy asks nobody; and a sum below the limit that may still grow is not settled
        const open = all.filter(p => !ask.includes(p) && (p.asks_sort || (!p.needed && !p.sure && p.missing.length)));
        const gets = all.filter(p => !ask.includes(p) && !open.includes(p) && p.needed);
        const rest = all.filter(p => !ask.includes(p) && !open.includes(p) && !p.needed);
        const part = (id, title, list, one) => (list.length ? `<section class="ed-group" aria-labelledby="${id}"><h3 id="${id}">${title} (${list.length})</h3><ul class="ed-cards">${list.map(one).join('')}</ul></section>` : '');
        return `${part('tx-h-ask', 'You decide', ask, EditionTax._sortHtml)}
            ${part('tx-h-open', 'Not decided', open, EditionTax._personHtml)}
            ${part('tx-h-gets', 'Get a 1099', gets, EditionTax._personHtml)}
            ${gets.some(p => !p.w9) ? `<p class="ed-meta tx-w9">${escapeHtml(EditionTax._w9.text)} ${EditionTax._linkHtml(EditionTax._w9.link)}</p>` : ''}
            ${rest.length ? `<details class="tx-fold"><summary>Need no 1099 (${rest.length})</summary><ul class="ed-cards">${rest.map(EditionTax._personHtml).join('')}</ul></details>` : ''}`;
    },

    _sortQuestion(p) { return EditionTax._data.questions.find(q => q.key === 'sort_1099' && q.about === `vendor:${p.vendor_id}`); },

    _boxName(box) {
        const [form, n] = String(box || '').split(':');
        return form ? `Form 1099-${form.toUpperCase()}, box ${n}` : '';
    },

    _paidHtml(p) {
        const rows = list => list.map(x => `<li>${x.date ? `${formatDate(x.date)}, ` : ''}${escapeHtml(x.what)}${x.number ? ` ${escapeHtml(x.number)}` : ''}: ${formatCurrency(x.amount)}${x.account ? ` <span class="ed-meta">${escapeHtml(x.account)}</span>` : ''}</li>`).join('');
        const rest = p.no_pay || [];
        const back = p.came_in || [];
        const n = p.payments.length;
        return `<details class="tx-fold"><summary>${n} ${n === 1 ? 'payment' : 'payments'}${p.left_out.length || rest.length || back.length ? ', some left out' : ''}</summary>${n ? `<ul class="tx-list">${rows(p.payments)}</ul>` : ''}
            ${p.left_out.length ? `<p class="ed-meta">Left out: the card company or payment service reports these.</p><ul class="tx-list">${rows(p.left_out)}</ul>` : ''}
            ${rest.length ? `<p class="ed-meta">Left out: this is no pay for work.</p><ul class="tx-list">${rows(rest)}</ul>` : ''}
            ${back.length ? `<p class="ed-meta">Money that came in and is not taken off this sum.</p><ul class="tx-list">${rows(back)}</ul>` : ''}</details>`;
    },

    _personHtml(p) {
        const name = escapeHtml(p.name);
        const missing = p.needed || !p.sure ? p.missing : [];
        const form = String(p.box || '').split(':')[0];
        const self = (EditionTax._data.copy || EditionTax._files('me').includes('contractors')) && p.needed && ['nec', 'misc'].includes(form);
        const q = p.answer && EditionTax._sortQuestion(p);
        return `<li class="ed-card${missing.length ? ' ed-card--look' : ''}" data-vendor="${Number(p.vendor_id)}"><div class="ed-card__what"><span class="ed-title">${name}</span>${p.company ? ` <span class="ed-meta">${escapeHtml(p.company)}</span>` : ''}
                <div><strong>${p.sure && !p.exact && !p.needed ? 'At most ' : ''}${formatCurrency(p.total)}</strong>${p.needed && EditionTax._boxName(p.box) ? ` on ${EditionTax._boxName(p.box)}` : ''}${p.tin ? `, tax ID ends in ${escapeHtml(p.tin)}` : ''}</div>
                ${q ? `<div class="ed-meta">You said: ${escapeHtml(EditionTax._said(q))} <button type="button" class="tx-plain" data-write aria-label="Change what you said about ${name}" onclick="EditionTax.resort(${Number(p.vendor_id)})">Change</button></div>` : ''}
                ${missing.map(m => `<div class="ed-why">${escapeHtml(m)}</div>`).join('')}${EditionTax._paidHtml(p)}</div>
            <div class="ed-card__do">${self ? `<a class="btn btn-secondary" href="${EditionTax._hash(`${form}-${Number(p.vendor_id)}`)}" aria-label="Open the form of ${name}">Form</a>` : ''}
                <a class="btn btn-secondary" href="#/vendors/${Number(p.vendor_id)}" aria-label="Open the vendor ${name}" onclick="return App.openOver(event, this.getAttribute('href'))">Vendor</a></div></li>`;
    },

    // What somebody was paid for decides the form: asked beside the payments.
    _sortHtml(p) {
        const q = EditionTax._sortQuestion(p);
        const id = `tx-sort-${Number(p.vendor_id)}`;
        // what is chosen and not saved stays when another vendor is saved
        const now = EditionTax._picked.get(p.vendor_id) ?? (EditionTax._isOpen(q) ? q.suggested : q.value);
        return `<li class="ed-card ed-card--look" data-vendor="${Number(p.vendor_id)}"><div class="ed-card__what">
            <form class="tx-sort" data-enter-submits data-about="${escapeHtml(q.about)}" data-key="${escapeHtml(q.key)}" onsubmit="EditionTax.sort(event)"><label for="${id}" class="ed-title">${escapeHtml(q.text)}</label>
                ${q.help ? `<p class="ed-meta">${escapeHtml(q.help)}</p>` : ''}<div class="tx-q__do" data-write>
                <select id="${id}" data-no-search required data-write onchange="EditionTax._picked.set(${Number(p.vendor_id)}, this.value)"><option value="">Choose...</option>${[...q.choices, [EditionTax.UNKNOWN, 'I don’t know']].map(([v, words]) => `<option value="${escapeHtml(v)}"${v === now ? ' selected' : ''}>${escapeHtml(words)}</option>`).join('')}</select>
                <button type="submit" class="btn btn-primary" data-write aria-label="Save for ${escapeHtml(p.name)}">Save</button></div></form>${EditionTax._paidHtml(p)}</div></li>`;
    },

    resort(vendor) {
        EditionTax._picked.delete(vendor);
        EditionTax._sorting = vendor;
        EditionTax._drawPeople(`[data-vendor="${vendor}"] select`);
    },

    _drawPeople(to) {
        $('#tx-people').innerHTML = EditionTax._peopleHtml();
        EditionTax._focus($(to) || $('#tx-people h3'));
    },

    // One "Save" may follow the other while the first still runs: each waits
    // for its turn, and the choices of the others stay as they are.
    sort(e) {
        e.preventDefault();
        const { about, key } = e.target.dataset;
        const { value } = e.target.querySelector('select');
        const vendor = Number(about.split(':')[1]);
        const button = e.target.querySelector('button');
        EditionTax._picked.set(vendor, value);
        const save = () => Edition.working(button, async () => {
            if (await EditionTax._putOrOld([{ about, key, value }])) toast('The books or the answers changed since this page was loaded. Here are the contractors as they are now.', 'error');
            if (EditionTax._picked.get(vendor) === value) EditionTax._picked.delete(vendor);
            const [data, found] = await Promise.all([API.get(`/edition/tax/${EditionTax._year}`), API.get(`/edition/tax/${EditionTax._year}/contractors`)]);
            Object.assign(EditionTax, { _data: data, _people: found.people, _sorting: EditionTax._sorting === vendor ? null : EditionTax._sorting });
            if (!$('#tx-people')) return;
            // whoever is at another vendor already stays there
            const at = document.activeElement && document.activeElement.closest('.tx-sort');
            const other = at && at.dataset.about !== about ? `#tx-people .tx-sort[data-about="${at.dataset.about}"] ${document.activeElement.matches('select') ? 'select' : 'button'}` : null;
            EditionTax._drawPeople(other || '#tx-people .tx-sort select');
        });
        EditionTax._sorts = EditionTax._sorts.then(save);
        return EditionTax._sorts;
    },

    // ------------------------------------------------------------ together

    // One thing at a time for this page; what goes wrong is said.
    async _doing(button, work) {
        if (EditionTax._busy) return;
        EditionTax._busy = true;
        try { await Edition.working(button, work); } finally { EditionTax._busy = false; }
    },

    _draw(to) {
        // an answer can come after the person has moved on to a form
        if (!$('#tx') || !/^#\/tax-season(\?|$)/.test(location.hash)) return;
        $('#tx').innerHTML = EditionTax._html();
        if (to) EditionTax._focus($(to));
    },

    async _again(to) {
        EditionTax._data = await API.get(`/edition/tax/${EditionTax._year}`);
        EditionTax._draw(to);
    },

    // The keyboard goes on where the page was drawn again.
    _focus(el) {
        if (!el) return;
        if (!el.matches('a, button, input, select, textarea')) el.tabIndex = -1;
        focusFor(el, _byKeyboard());
    },

    // ------------------------------------------------------------ elsewhere

    // On the Inbox: what is due soon, without a figure.
    remindersHtml(list) {
        if (!list || !list.length) return '';
        return `<section class="ed-group" aria-labelledby="ed-h-tax"><h3 id="ed-h-tax">Tax season</h3><ul class="ed-cards">${list.map(r => `<li class="ed-card${r.late ? ' ed-card--look' : ''}" data-tax="${escapeHtml(r.item)}">
            <div class="ed-card__what"><a class="ed-title" href="#/tax-season">${escapeHtml(r.title)}</a><div class="${r.late ? 'ed-why' : 'ed-meta'}">${r.late ? 'This was due on' : 'By'} ${EditionTax._day(r.date)}</div></div>
            <div class="ed-card__do"><button type="button" class="btn btn-secondary" data-write aria-label="Remind me in a week: ${escapeHtml(r.title)}" onclick="EditionTax.later(this)">In a week</button>
                <a class="btn btn-primary" href="#/tax-season" aria-label="Open Tax season for ${escapeHtml(r.title)}">Open</a></div></li>`).join('')}</ul></section>`;
    },

    later(button) {
        const card = button.closest('[data-tax]');
        const day = new Date();
        day.setDate(day.getDate() + 7);
        const until = `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`;
        return EditionTax._doing(button, async () => {
            await API.post(`/edition/tax/${EditionTax.season()}/marks`, { item: card.dataset.tax, state: 'later', until }, { readOnly: true });
            toast(`You are reminded again on ${EditionTax._day(until)}.`);
            await App.navigate(location.hash);
        });
    },

    // Under Tax Forms. Where that entry is not to be seen (Payroll & HR put
    // away, or a sign-in that has no payroll), beside Reports.
    placeEntry() {
        const li = p => $(`#sidebar .nav-link[data-page="${p}"]`)?.closest('li');
        const [ours, forms, reports] = ['tax-season', 'hr-tax-forms', 'reports'].map(li);
        if (!ours || !forms || !reports) return false;
        const after = forms.hidden ? reports : forms;
        if (after.nextElementSibling === ours) return false;
        after.after(ours);
        return true;
    },
};

Edition.install('Tax season', () => {
    App.routes['/tax-season'] = { page: 'tax-season', label: 'Tax season', render: (_id, query) => EditionTax.render(query) };
    App.routes['/tax-season/:id'] = { page: 'tax-season', label: 'Tax season', render: (id, query) => EditionTax.renderScreen(id, query) };
    const at = FastRack.CATALOG.findIndex(c => c.id === 'hr_tax_forms') + 1;
    FastRack.CATALOG.splice(at, 0, { id: 'edition_tax', label: 'Tax season', kind: 'nav', target: '#/tax-season', page: 'tax-season' });
    $('#sidebar .nav-link[data-page="hr-tax-forms"]').closest('li').insertAdjacentHTML('afterend', `<li>
        <a href="#/tax-season" class="nav-link" data-page="tax-season"><span class="nav-icon" aria-hidden="true">&#9745;</span>
        Tax season</a></li>`);
    // what hides an entry goes by the heading it stands under: once it has
    // moved, that is asked again, of the list that was applied last
    const [sync, apply] = [App.syncSidebarHidden, App.applyHiddenMenu];
    let applied = null;
    App.applyHiddenMenu = function (s) {
        applied = s;
        return apply.apply(this, arguments);
    };
    App.syncSidebarHidden = function () {
        sync.apply(this, arguments);
        if (EditionTax.placeEntry()) App.applyHiddenMenu(applied || App.settings);
    };
});
Edition.install('the line on Tax Forms', () => Edition.afterRender(TaxFormsPage, root => {
    root.querySelector('.page-header').insertAdjacentHTML('afterend', '<p class="note--plain ed-note">Doing this for the IRS or your accountant? Use <a href="#/tax-season">Tax season</a>.</p>');
}));
