/* AI in one place. Settings, Connections, AI: which AI helps, where the
   books' words go, what it costs, and the switch that turns all of it off.
   The same label and the same "it is off" wherever an AI answers: AI Insights
   and AI Analysis, and the question box on the Inbox. The rules themselves
   are the server's (app/edition/ai_use.py). */

/* What the server says about AI in this company, as every page shows it. */
const EditionAIState = {
    now: null,  // null while the server has not said: pages stay as upstream made them
    RESTORED: 'These books were restored from a backup, so AI is off.',

    async load() {
        const r = await API.revalidate('/edition/ai');
        EditionAIState.now = r.status === 200 && r.body && typeof r.body.off === 'boolean' ? r.body : null;
        return EditionAIState.now;
    },

    where() {
        const s = EditionAIState.now;
        return s && s.ready && !s.off ? s.where_text || '' : '';
    },

    // Right before something is sent: the page may have been open since an
    // administrator chose another AI. False: nothing is sent, and it is said.
    async asShown() {
        const was = EditionAIState.now;
        const shown = EditionAIState.where();
        if (!await EditionAIState.load() && was) {
            EditionAIState.now = was;
            toast('PraxeumBooks could not check which AI is in use. Nothing was sent. Try again.', 'error');
            return false;
        }
        const where = EditionAIState.where();
        if (where === shown) return true;
        toast(where ? `The AI in use has changed. ${where} from now on. Nothing was sent yet: if that is right, press again.`
            : 'No AI can be asked any more. Nothing was sent.', 'error');
        return false;
    },

    labelHtml(where = EditionAIState.where()) {
        return where ? `<span class="ed-where">${escapeHtml(where)}</span>` : '';
    },

    // The one quiet line in place of an AI that cannot be asked now.
    quietHtml() {
        const s = EditionAIState.now;
        if (!s || (s.ready && !s.off)) return '';
        return `<p class="ed-lead ed-ai-quiet">${escapeHtml(s.off ? (s.restored ? EditionAIState.RESTORED : 'All AI is turned off.') : s.why || 'No AI is connected yet.')} <a href="#/settings" data-admin data-write onclick="EditionAIState.toSettings()">AI settings</a></p>`;
    },

    toSettings() {
        try { sessionStorage.setItem('settings_focus', 'settings-edition-ai'); } catch (e) { /* it opens at its top */ }
    },
};

/* Settings, Connections: AI. Upstream's AI Insights form and the Claude Code
   panel are moved in under the choice they belong to. */
const EditionAIPage = {
    // the choice being looked at, when it is not the one in use
    _look: null,
    _found: [],
    _asked: false,  // the four lines on the page are as new as the rest of it
    _checking: false,
    _again: false,
    _keyed: '',        // the address the typed key is for, once a program there asked for it
    _changing: false,  // another key is being typed in place of the saved one

    // [its name, what it means, what it costs, where the words go]
    CHOICES: {
        claude: ['My Claude plan (Claude Code)', 'Claude works in its own window and prepares entries for your Inbox.',
            'Needs a paid Claude plan and uses its limits. Nothing more to pay.', 'What it reads is sent to Anthropic, the maker of Claude.'],
        key: ['A pay-per-use key', 'AI Insights, questions about your books, and entries prepared for your Inbox, here in PraxeumBooks.',
            'You pay the company you choose for each use, up to a limit you set.', 'What it reads is sent to that company.'],
        local: ['AI on this computer or network', 'The same, with an AI program you installed yourself, such as Ollama or LM Studio.',
            'No cost per use. It needs a strong computer.', 'What it reads stays on your computer or network.'],
        none: ['No AI', 'Your books, schedules and checks work as before.', 'No cost.', 'Nothing is sent.'],
    },

    // It stands outside the Settings form, as Bank Feeds does: its boxes save
    // themselves, and Save Settings neither sends them nor calls them unsaved.
    section() {
        const radio = (name, value, title, text) => `<label class="ed-mode"><input type="radio" name="${name}" value="${value}" data-admin data-write onchange="EditionAIPage.${name === 'ed-ai-choice' ? 'choose' : 'books'}(this.value)">
            <span><strong>${title}</strong>${text ? `<br>${text}` : ''}</span></label>`;
        return `<div class="settings-section" data-group="connections" id="settings-edition-ai" role="group" aria-labelledby="settings-h-edition-ai">
            <div class="settings-h-row"><h3 id="settings-h-edition-ai">AI</h3>${hintList('AI', [
                { id: 'ed-ai-help', text: `You do not need AI to use PraxeumBooks. If you want its help, choose where it comes from.
                Whatever you choose, AI never changes your books by itself: what it prepares waits in your <a href="#/inbox">Inbox</a> for your yes.
                It can be wrong, so check its figures before you rely on them.` },
                { name: 'A pay-per-use key', id: 'ed-ai-key-help', text: `A key is a long password that lets PraxeumBooks ask an AI for you. You make it on the AI company's own website,
                where you also set up how you pay them.` },
                { name: 'AI on this computer or network', id: 'ed-ai-local-help', text: `Some of these programs also list models that run on their maker's own servers.
                PraxeumBooks leaves those out. If your program asks for a key, its own settings show it.` },
            ])}</div>
            <p class="hint hint--locked ed-note hidden" data-admin-note>AI settings are changed by an administrator.</p>
            <fieldset class="ed-modes"><legend>Which AI should help?</legend>
                ${Object.entries(EditionAIPage.CHOICES).map(([key, [title, ...text]]) => radio('ed-ai-choice', key, title, text.join(' '))).join('')}
            </fieldset>
            <div id="ed-ai-now" class="note--plain ed-note" role="status">Checking…</div>
            <div class="ed-ai-part" data-choice="claude" hidden>
                <h4 id="ed-cc-h">Four steps</h4>
                <ul id="ed-cc-lines" class="ed-checks" aria-labelledby="ed-cc-h" aria-live="polite" tabindex="-1"><li>Checking…</li></ul>
                <div id="ed-cc-more"></div>
            </div>
            <div class="ed-ai-part" data-choice="key" hidden>
                <p class="ed-lead">Choose the company under Provider. Make a key on its website<span id="ed-ai-getkey"></span> and paste it here. Choose a model from the list, then press Save AI settings.</p></div>
            <div class="ed-ai-part" data-choice="local" hidden>
                <div id="ed-ai-server" class="note--caution ed-note" hidden>PraxeumBooks runs on a server here, so this AI would run on that server, or on your office network.
                    <button type="button" class="btn btn-sm btn-secondary" data-admin onclick="EditionAIPage.save({ local_on_server: true })">Allow it</button></div>
                <div id="ed-ai-steps">
                <h4>1. Find your AI program</h4>
                <p class="ed-lead">Install it and start it first.</p>
                <div class="ed-ai-row"><button type="button" class="btn btn-secondary" data-admin onclick="EditionAIPage.find(this)">Find it</button>
                    <span id="ed-ai-here">It looks on this computer.</span></div>
                <div class="ed-ai-row"><label for="ed-ai-url">Or its address, if it runs on another computer in your network</label>
                    <input type="url" id="ed-ai-url" data-admin placeholder="http://192.168.1.20:11434" autocomplete="off" autocapitalize="off" spellcheck="false" oninput="EditionAIPage.drawKey()" onkeydown="EditionAIPage.enter(event, 'ed-ai-look')">
                    <button type="button" id="ed-ai-look" class="btn btn-secondary" data-admin onclick="EditionAIPage.lookThere(this)">Look there</button></div>
                <div id="ed-ai-key-row" class="ed-ai-row"><label for="ed-ai-key">Key (only if your AI asks for one)</label>
                    <input type="password" id="ed-ai-key" data-admin data-write autocomplete="off" maxlength="4096" aria-describedby="ed-ai-key-said" oninput="EditionAIPage.drawKey()" onkeydown="EditionAIPage.keyEnter(event)">
                    <button type="button" id="ed-ai-key-save" class="btn btn-secondary" data-admin data-write hidden onclick="EditionAIPage.saveKey(this)">Save the key</button>
                    <button type="button" id="ed-ai-key-keep" class="btn btn-secondary" data-admin data-write hidden onclick="EditionAIPage.changeKey(false)">Keep the saved one</button></div>
                <div id="ed-ai-key-saved" class="ed-ai-row" hidden><span>A key is saved.</span>
                    <button type="button" id="ed-ai-key-change" class="btn btn-sm btn-secondary" data-admin data-write onclick="EditionAIPage.changeKey(true)">Change</button>
                    <button type="button" class="btn btn-sm btn-secondary" data-admin data-write onclick="EditionAIPage.removeKey()">Remove</button></div>
                <p id="ed-ai-key-said" class="ed-note note--caution" role="status" hidden></p>
                <p id="ed-ai-http" class="ed-meta" hidden></p>
                <h4>2. Choose a model and try it</h4>
                <div class="ed-ai-row"><label for="ed-ai-model">Model</label>
                    <select id="ed-ai-model" data-admin data-no-search disabled onchange="EditionAIPage.picked()"><option value="">Find your AI program first</option></select>
                    <button type="button" id="ed-ai-try" class="btn btn-secondary" data-admin disabled aria-describedby="ed-ai-long" onclick="EditionAIPage.tryIt(this)">Try it</button>
                    <button type="button" id="ed-ai-use" class="btn btn-primary" data-admin disabled onclick="EditionAIPage.use(this)">Use this AI</button></div>
                <p id="ed-ai-long" class="ed-meta">"Try it" can take several minutes on a computer without a graphics card.</p>
                <p id="ed-ai-said" class="ed-note note--plain" role="status" hidden></p></div>
            </div>
            <fieldset class="ed-modes ed-ai-books"><legend>Are these your own books, or a client's?</legend>
                ${radio('ed-ai-books', 'own', 'My own', '')}
                ${radio('ed-ai-books', 'client', "A client's", 'You keep these books for somebody else.')}
            </fieldset>
            <div id="ed-ai-client" hidden></div>
            <div id="ed-ai-papers" hidden><h4>Receipts, bills and statements</h4>
                <label class="ed-switch"><input type="checkbox" role="switch" id="ed-ai-pages" data-admin aria-describedby="ed-ai-pages-help" onchange="EditionAIPage.pages(this.checked)"> Let the AI read pages the app cannot read itself</label>
                <p id="ed-ai-pages-help" class="ed-meta"></p>
                <div id="ed-ai-photos-row" hidden><label class="ed-switch"><input type="checkbox" role="switch" id="ed-ai-photos" data-admin aria-describedby="ed-ai-photos-help" onchange="EditionAIPage.photos(this.checked)"> Let Claude Code see pages whose numbers cannot be covered</label>
                <p id="ed-ai-photos-help" class="ed-meta">The bank and tax numbers PraxeumBooks can find are covered before Claude Code sees a page. On a photo without readable words it can find none, so such a page is not shown unless you allow it here.</p></div></div>
            <h4>Cost and the off switch</h4>
            <p id="ed-ai-month" class="ed-lead"></p>
            <div class="ed-ai-row"><label for="ed-ai-limit">Stop at this much in a month</label>
                <input type="number" class="money" id="ed-ai-limit" data-admin step="any" aria-describedby="ed-ai-limit-help" onchange="EditionAIPage.limit(this)">
                <span id="ed-ai-limit-help" class="ed-meta">0 means nothing that costs money is asked. Your Claude plan is not part of this.</span></div>
            <label class="ed-switch" data-write><input type="checkbox" role="switch" id="ed-ai-off" aria-describedby="ed-ai-off-help" onchange="EditionAIPage.turnOff(this.checked)"> Turn off all AI</label>
            <p id="ed-ai-off-help" class="ed-meta">Claude Code, AI Insights and questions stop at once. Your settings are kept.</p>
        </div>`;
    },

    // Drawn for a client's books only: most people never see it.
    _clientHtml() {
        return `<p id="ed-ai-consent" class="ed-note" role="status"></p>
            <div class="ed-ai-row"><span><label for="ed-ai-who">Who said yes</label> <input type="text" id="ed-ai-who" data-admin maxlength="120" autocomplete="off" onkeydown="EditionAIPage.enter(event, 'ed-ai-agreed')"></span>
                <span><label for="ed-ai-when">On</label> <input type="date" id="ed-ai-when" data-admin></span>
                <button type="button" id="ed-ai-agreed" class="btn btn-secondary" data-admin onclick="EditionAIPage.agreed(this)">Note the client's yes</button>
                <button type="button" id="ed-ai-back" class="btn btn-secondary" data-admin onclick="EditionAIPage.takenBack()">The client said no</button></div>`;
    },

    // ---------------------------------------------- what is in use, drawn

    // What is in use, as far as one choice can say it.
    _chosen(s) {
        if (s && s.off) return 'none';
        if (s && s.provider) return s.provider === 'local' ? 'local' : 'key';
        return EditionAI.live ? 'claude' : null;
    },

    async load() {
        if (!$('#settings-edition-ai')) return;
        await EditionAIState.load();
        EditionAIPage.draw();
    },

    // The parts above a landing fill in late; what has the focus stays
    // where it is on the screen, as Bank Feeds' own late filling does it.
    _still(work) {
        const el = document.activeElement;
        const content = $('#content');
        const held = !!content && !!el && el !== content && content.contains(el);
        const top = held ? el.getBoundingClientRect().top : 0;
        work();
        if (held && el.isConnected) {
            const moved = el.getBoundingClientRect().top - top;
            if (moved) content.scrollTop += moved;
        }
    },

    draw(s = EditionAIState.now) {
        if (!$('#settings-edition-ai')) return;
        EditionAIPage._still(() => {
            const choice = EditionAIPage._look || EditionAIPage._chosen(s);
            for (const r of $$('[name="ed-ai-choice"]')) r.checked = r.value === choice;
            for (const p of $$('.ed-ai-part')) p.hidden = p.dataset.choice !== choice;
            // the two moved in are sections of their own to the page's list
            // of groups, which takes one not marked hidden for one in view
            const key = $('#settings-ai');
            key.hidden = choice !== 'key';
            // upstream's own form, not a copy: it stays at its old place in
            // the Settings form until this choice is looked at
            const place = $('.ed-ai-part[data-choice="key"]');
            if (!key.hidden && !place.contains(key)) place.append(key);
            $('#settings-claude-code').hidden = choice !== 'claude' || !EditionAI.may;
            const now = $('#ed-ai-now');
            const html = EditionAIPage._nowHtml(s);
            // read out when it changes, not each time the page is drawn
            if (now.dataset.was !== html) { now.innerHTML = html; now.dataset.was = html; }
            if (s) EditionAIPage._drawRules(s);
        });
        const showing = $('.ed-ai-part[data-choice="claude"]');
        if (!showing.hidden && !EditionAIPage._asked) {
            EditionAIPage._asked = true;
            EditionAIPage.check();
        }
    },

    _nowHtml(s) {
        const say = [];
        if (!s) return 'PraxeumBooks could not read the AI settings. Reload the page to try again.';
        if (s.off) {
            const restored = `<strong>${EditionAIState.RESTORED}</strong> Nothing from your books goes to an AI until an administrator turns it on again.
                ${s.books === 'client' ? 'Note the client\'s yes again too. ' : ''}This month's cost is counted from what the backup had.`;
            return `${s.restored ? restored : '<strong>All AI is off.</strong> Nothing from your books goes to an AI.'}
                <button type="button" class="btn btn-sm btn-secondary" data-admin onclick="EditionAIPage.turnOff(false)">Turn AI on again</button>`;
        }
        if (s.ready) say.push(`AI Insights and questions use <strong>${escapeHtml(s.label || s.provider)}</strong>${s.model ? `, ${escapeHtml(s.model)}` : ''}. ${EditionAIState.labelHtml(s.where_text)}`);
        else say.push(s.provider ? escapeHtml(s.why || '') : 'AI Insights and questions have no AI yet.');
        // on this page the one who can change that is asked to
        if (s.ready && s.provider === 'local' && s.prepares === false) {
            say.push('It has not shown yet that it can prepare entries, so it only answers questions. Trying it can take several minutes on a computer without a graphics card. <button type="button" class="btn btn-sm btn-secondary" data-admin onclick="EditionAIPage.tryInUse(this)">Try it now</button>');
        }
        if (s.provider) say[0] += ' <button type="button" class="btn btn-sm btn-secondary" data-admin onclick="EditionAIPage.stop(this)">Stop using this AI</button>';
        if (EditionAI.live) {
            say.push(s.books === 'client' && !s.consent ? '<strong>Claude Code</strong> is connected, and waits for the client\'s yes.'
                : `<strong>Claude Code</strong> is connected. ${EditionAIState.labelHtml('Sent to Anthropic')}`);
        }
        return say.map(t => `<div>${t}</div>`).join('');
    },

    _drawRules(s) {
        for (const r of $$('[name="ed-ai-books"]')) r.checked = r.value === s.books;
        // what is typed and not saved yet is not typed over
        const fill = (id, value) => {
            const el = $(id);
            if (el === document.activeElement || el.dataset.saved === String(value)) return;
            el.value = value;
            el.dataset.saved = value;
        };
        const client = $('#ed-ai-client');
        client.hidden = s.books !== 'client';
        if (!client.hidden) EditionAIPage._drawClient(client, s.consent || {}, fill);
        const local = s.local || {};
        $('#ed-ai-server').hidden = local.allowed !== false;
        $('#ed-ai-steps').hidden = local.allowed === false;
        if (local.server) $('#ed-ai-here').textContent = 'It looks on the server that runs PraxeumBooks.';
        if (local.scope === 'network') fill('#ed-ai-url', local.url || '');
        EditionAIPage.drawKey(s);
        EditionAIPage._drawPages(s);
        const m = s.month || {};
        fill('#ed-ai-limit', m.limit ?? '');
        $('#ed-ai-month').textContent = `This month: about ${formatCurrency(m.spent || 0)} of ${formatCurrency(m.limit || 0)}.`
            + `${m.estimated ? ' Some prices are not known, so this is a guess.' : ''} The AI company's own bill is what counts.`;
        const off = $('#ed-ai-off');
        off.checked = s.off;
        // anyone who keeps the books may stop it; starting it is the administrator's
        off.disabled = s.off && !App.isAdmin();
        $('#ed-ai-off-help').textContent = off.disabled ? 'An administrator can turn it on again.'
            : 'Claude Code, AI Insights and questions stop at once. Your settings are kept.';
    },

    // Off until somebody turns them on: a whole page goes along, not a figure.
    _drawPages(s) {
        $('#ed-ai-papers').hidden = typeof s.pages !== 'boolean';
        const box = $('#ed-ai-pages');
        const local = s.provider === 'local';
        box.checked = !!s.pages;
        box.disabled = !App.isAdmin() || (!s.provider && !s.pages);
        $('#ed-ai-photos-row').hidden = !EditionAI.live || typeof s.assistant_photos !== 'boolean';
        $('#ed-ai-photos').checked = !!s.assistant_photos;
        $('#ed-ai-photos').disabled = !App.isAdmin();
        $('#ed-ai-pages-help').textContent = `PraxeumBooks reads most pages itself, and those are sent to nobody. ${!s.provider
            ? 'For the rest, connect a pay-per-use key or an AI on this computer first. Your Claude plan is not used for this.'
            : local ? 'The rest goes to your own AI, at no cost per page. It needs a model that can look at pictures.'
                : `The rest is sent to ${s.label} as a picture. The bank and tax numbers PraxeumBooks can find are covered; a photo without readable words goes with everything that is on it. ${s.page_cost || 'A page costs about 1 to 10 cents with most models.'} It counts toward the limit below.`}${s.provider
            ? ' For a vendor it has not seen before, it also asks this AI for a category, with the vendor\'s name and the names of your categories and nothing else.' : ''} You still say yes to every entry.`;
    },

    photos(allowed) { return EditionAIPage.save({ assistant_photos: allowed }, allowed ? 'Claude Code may see them now' : 'Claude Code does not see them now'); },

    pages(pages) { return EditionAIPage.save({ pages }, pages ? 'The AI may read pages now' : 'The AI reads no pages now'); },

    _drawClient(box, { who, date }, fill) {
        if (!box.innerHTML) box.innerHTML = EditionAIPage._clientHtml();
        const noted = $('#ed-ai-consent');
        noted.className = `ed-note ${who ? 'note--ok' : 'note--caution'}`;
        noted.textContent = who ? `Noted: ${who} said yes${date ? ` on ${formatDate(date)}` : ''}.`
            : 'AI that sends the books to another company stays off until you note the client\'s yes. AI on your own computer or network works.';
        fill('#ed-ai-who', who || '');
        fill('#ed-ai-when', String(date || todayISO()).slice(0, 10));
        $('#ed-ai-back').hidden = !who;
    },

    // ------------------------------------------------- the three questions

    // Looking at a choice changes nothing; what makes it the one in use is
    // in its own part. "No AI" has no part: it is the switch.
    async choose(choice) {
        EditionAIPage._look = choice;
        if (choice === 'none' && !(EditionAIState.now && EditionAIState.now.off)) await EditionAIPage.turnOff(true);
        else EditionAIPage.draw();
    },

    // A jump to a part that is not showing: Analytics' way to the key, the
    // Inbox's way to Claude Code, Find a setting.
    reveal(target) {
        const el = typeof target === 'string' ? document.getElementById(target) : target;
        const choice = !el || !el.closest ? '' : el.closest('#settings-ai') ? 'key' : el.closest('#settings-claude-code') ? 'claude' : '';
        if (!choice || !$(`.ed-ai-part[data-choice="${choice}"]`).hidden) return;
        EditionAIPage._look = choice;
        EditionAIPage.draw();
    },

    async save(change, said) {
        try {
            await API.put('/edition/ai', change, { readOnly: true });
            if (said) toast(said);
            return true;
        } catch (err) {
            toast(err.message, 'error');
            return false;
        } finally {
            EditionAIPage._asked = false;  // the fourth line may say otherwise now
            await EditionAIPage.load();
        }
    },

    turnOff(off) {
        EditionAIPage._look = off ? 'none' : null;
        const inNote = $('#ed-ai-now').contains(document.activeElement);
        return EditionAIPage.save({ off }, off ? 'All AI is off' : 'AI is on again').then(done => {
            if (!done) { EditionAIPage._look = null; EditionAIPage.draw(); }
            // the button pressed is gone: the keyboard goes to its switch
            else if (inNote) focusFor($('#ed-ai-off'), _byKeyboard());
        });
    },

    books(books) { return EditionAIPage.save({ books }); },

    async agreed(button) {
        const who = $('#ed-ai-who');
        if (!who.value.trim()) { toast('Write who said yes: the client\'s own name.', 'error'); who.focus(); return; }
        await Edition.working(button, () => EditionAIPage.save({ consent: { who: who.value.trim(), date: $('#ed-ai-when').value || todayISO() } }, 'Noted'));
    },

    async takenBack() {
        if (await askConfirm('Take back the client\'s yes? AI that sends the books to another company stops at once.')) return EditionAIPage.save({ consent: null }, 'Taken back');
        return null;
    },

    // Saved as it is left, by Save Settings too, as the other choices here
    // are. A box that was not saved goes back to what counts.
    async limit(box) {
        const back = () => { box.value = EditionAIState.now?.month?.limit ?? box.dataset.saved; };
        if (!box.value || Number(box.value) < 0) { toast('The limit was not changed. Write an amount, or 0.', 'error'); back(); return; }
        if (!await EditionAIPage.save({ month_limit: box.value }, 'Limit saved')) back();
    },

    // these boxes are in no form, so Enter would do nothing
    enter(e, id) {
        if (e.key !== 'Enter') return;
        e.preventDefault();
        document.getElementById(id).click();
    },

    // --------------------------------------------- Claude Code, four lines

    async check() {
        EditionAIPage._again = true;
        if (EditionAIPage._checking) return;
        EditionAIPage._checking = true;
        let r;
        // asked for again meanwhile: what was being read is from before that
        while (EditionAIPage._again) {
            EditionAIPage._again = false;
            r = await API.revalidate('/edition/ai/claude-code');
        }
        EditionAIPage._checking = false;
        const list = $('#ed-cc-lines');
        if (!list) return;
        const said = r.status === 200 && r.body && Array.isArray(r.body.lines) ? r.body : null;
        if (said && said.call) EditionAI.call = said.call;
        const html = said ? said.lines.map(EditionAIPage._lineHtml).join('')
            : `<li>${App.isAdmin() ? 'PraxeumBooks could not check Claude Code. Connecting it below still works.' : 'An administrator connects Claude Code.'}</li>`;
        const more = !said ? '' : (said.warn || []).map(w => `<p class="note--caution ed-note">${escapeHtml(w)}</p>`).join('')
            + (said.here && said.lines.some(l => !l.ok) ? '<p class="ed-meta">When you come back to this window, it is checked again.</p>' : '');
        // unchanged: nothing is drawn, so nothing is read out and no button moves
        if (list.dataset.was === html && $('#ed-cc-more').dataset.was === more) return;
        const had = list.contains(document.activeElement);
        EditionAIPage._still(() => {
            list.innerHTML = html;
            list.dataset.was = html;
            $('#ed-cc-more').innerHTML = more;
            $('#ed-cc-more').dataset.was = more;
        });
        if (had) (list.querySelector('button') || list).focus({ preventScroll: true });
    },

    _lineHtml(line, n) {
        const [mark, word, kind] = line.ok ? ['&#10003;', 'Done', 'ok'] : line.ok === false ? [String(n + 1), 'To do', 'look'] : ['?', 'Not known', 'look'];
        const d = (!line.ok && line.do) || {};
        const link = /^https:\/\//.test(d.link || '') ? ` <a href="${escapeHtml(d.link)}" target="_blank" rel="noopener">${d.command ? 'Read more' : escapeHtml(d.label)}</a>` : '';
        const act = d.command ? `<div class="ed-ai-command"><code>${escapeHtml(d.command)}</code>
                <button type="button" class="btn btn-sm btn-secondary" aria-label="${escapeHtml(d.label)}" onclick="EditionAIPage.copy(this)">Copy</button>${link}</div>` : link;
        return `<li class="ed-check--${kind}"><span class="ed-mark" role="img" aria-label="${word}">${mark}</span><span>${escapeHtml(line.text)}${act}</span></li>`;
    },

    copy(button) {
        const code = button.parentElement.querySelector('code');
        return copyToClipboard(code.textContent, 'Command', code);
    },

    // ------------------------------------- AI on this computer or network

    async find(button) {
        await Edition.working(button, async () => {
            EditionAIPage._keySays('');
            const found = await API.get('/edition/ai/local/find');
            const shut = found.filter(p => p.wants_key);
            // the typed key is one program's: with two that ask, a person says whose
            if (shut.length === 1 && EditionAIPage._key()) {
                const said = await EditionAIPage._withKey('look', { url: shut[0].url, scope: 'computer' });
                Object.assign(said.wants_key ? shut[0] : shut.pop(), { wants_key: false }, said);
            }
            const open = found.filter(p => !p.wants_key);
            if (open.length || !shut.length) {
                EditionAIPage._offer(open, 'computer',
                    'Nothing was found. Start your AI program, make sure its local server is on, then press Find it again.');
            }
            if (shut.length === 1) EditionAIPage._keySays(`${shut[0].name}: ${shut[0].sentence}`, shut[0].url);
            else if (shut.length) EditionAIPage._keySays(`${shut.map(p => p.name).join(' and ')} want a key. Write the address of the one you use, type its key, then press Look there.`);
        });
    },

    // The key goes only to a program that asked for one: first without it.
    async _withKey(what, body) {
        const send = key => API.post(`/edition/ai/local/${what}`, { ...body, ...(key ? { local_api_key: key } : {}) }, { readOnly: true });
        const key = EditionAIPage._key();
        const known = EditionAIPage._keyed === body.url;
        let said = await send(known ? key : '');
        if (said.wants_key && key && !known) {
            EditionAIPage._keyed = body.url;
            said = await send(key);
        }
        EditionAIPage._keySays(said.wants_key ? said.sentence : '', body.url);
        return said;
    },

    async lookThere(button) {
        const url = $('#ed-ai-url').value.trim();
        if (!url) { toast('Write the address first.', 'error'); $('#ed-ai-url').focus(); return; }
        await Edition.working(button, async () => {
            // only a look: what is in use stays in use until "Use this AI"
            const { models, wants_key } = await EditionAIPage._withKey('look', { url, scope: 'network' });
            if (!wants_key) EditionAIPage._offer([{ name: 'That computer', url, models }], 'network',
                'An AI program answered, but it has no model yet. Add one in that program, then look again.');
        });
    },

    // One list: each model under the program it is in.
    _offer(programs, scope, nothing) {
        EditionAIPage._found = programs.flatMap(p => (p.models || []).map(m => ({ url: p.url, scope, model: m,
            from: [p.name, p.version].filter(Boolean).join(' ') })));
        const found = EditionAIPage._found;
        const groups = [...new Set(found.map(f => f.from))];
        const list = $('#ed-ai-model');
        list.innerHTML = `<option value="">${found.length ? 'Choose a model...' : 'Find your AI program first'}</option>` + groups.map(from =>
            `<optgroup label="${escapeHtml(from)}">${found.map((f, n) => (f.from === from ? `<option value="${n}">${escapeHtml(f.model)}</option>` : '')).join('')}</optgroup>`).join('');
        list.disabled = !found.length;
        if (found.length === 1) list.value = '0';
        EditionAIPage.picked();
        if (found.length) { EditionAIPage._say(''); list.focus(); } else EditionAIPage._say(nothing, 'caution');
    },

    _pick() { return EditionAIPage._found[$('#ed-ai-model').value] || null; },

    picked() {
        const pick = EditionAIPage._pick();
        for (const id of ['#ed-ai-try', '#ed-ai-use']) $(id).disabled = !pick;
        EditionAIPage._say('');
        EditionAIPage.drawKey();
    },

    // ------------------------------- the key of an AI program that wants one

    _key() { return $('#ed-ai-key-row').hidden ? '' : $('#ed-ai-key').value.trim(); },

    // http://Host:80/ and host are one address, as the server has it
    _origin(url) {
        try { return new URL(/:\/\//.test(url) ? url : `http://${url}`).origin; } catch (e) { return url; }
    },

    drawKey(s = EditionAIState.now) {
        const { key, url, scope } = (s && s.local) || {};
        const pick = EditionAIPage._pick();
        const inUse = !!url && (!pick || EditionAIPage._origin(pick.url) === url);
        const saved = !!key && !EditionAIPage._changing;
        $('#ed-ai-key-row').hidden = saved;
        $('#ed-ai-key-saved').hidden = !saved;
        $('#ed-ai-key-keep').hidden = !key;
        const save = $('#ed-ai-key-save');
        save.hidden = !inUse || !EditionAIPage._key();
        save.textContent = `Save the key for ${String(url).replace(/^https?:\/\//, '')}`;
        // said before "Use this AI" is pressed, not after
        const gone = key && !inUse && !EditionAIPage._key() ? `The saved key belongs to ${url}. It is forgotten when you use this AI. ` : '';
        const typed = $('#ed-ai-url').value.trim();
        const at = pick ? (pick.scope === 'network' ? pick.url : '') : typed || (scope === 'network' ? url : '');
        const open = at && /^http:\/\/(?!localhost\b|127\.|\[::1\])/.test(EditionAIPage._origin(at));
        const line = $('#ed-ai-http');
        line.textContent = gone + (!open ? '' : `${EditionAIPage._key() || key ? 'The key and your data travel' : 'Your data travels'} unencrypted in your network. Use https if your AI offers it.`);
        line.hidden = !line.textContent;
    },

    // What a program said about the key, at its box.
    _keySays(text, url = '') {
        const line = $('#ed-ai-key-said');
        line.hidden = !text;
        line.textContent = text;
        if (!text) return;
        if (url) EditionAIPage._keyed = url;
        if (!$('#ed-ai-key-saved').hidden) EditionAIPage._changing = true;
        EditionAIPage.drawKey();
        $('#ed-ai-key').focus();
    },

    // On to what the key was typed for.
    keyEnter(e) {
        if (e.key !== 'Enter') return;
        e.preventDefault();
        const typed = $('#ed-ai-url').value.trim();
        if (!$('#ed-ai-key-save').hidden) $('#ed-ai-key-save').click();
        else if (typed && (!EditionAIPage._keyed || EditionAIPage._keyed === typed)) $('#ed-ai-look').click();
        else $('[onclick="EditionAIPage.find(this)"]').click();
    },

    changeKey(on) {
        EditionAIPage._changing = on;
        $('#ed-ai-key').value = '';
        EditionAIPage._keySays('');
        EditionAIPage.drawKey();
        $(on ? '#ed-ai-key' : '#ed-ai-key-change').focus();
    },

    async saveKey(button) {
        await Edition.working(button, async () => {
            if (!await EditionAIPage.save({ local_api_key: EditionAIPage._key() }, 'Key saved')) return;
            EditionAIPage._keyDone();
            $('#ed-ai-key-change').focus();
        });
    },

    async removeKey() {
        if (!await askConfirm('Remove the saved key? If your AI asks for it, you have to type it again.')) return;
        if (await EditionAIPage.save({ local_api_key: null }, 'Key removed')) $('#ed-ai-key').focus();
    },

    _keyDone() {
        EditionAIPage._changing = false;
        $('#ed-ai-key').value = '';
        EditionAIPage._keySays('');
        EditionAIPage.drawKey();
    },

    _say(text, kind = 'plain') {
        const line = $('#ed-ai-said');
        line.hidden = !text;
        line.className = `ed-note note--${kind}`;
        line.textContent = text;
    },

    tryIt(button) { return EditionAIPage._try(button, EditionAIPage._pick()); },

    // The one in use, as it is saved: with the saved key, if it has one.
    tryInUse(button) {
        const { local, model } = EditionAIState.now;
        EditionAIPage._look = 'local';
        EditionAIPage.draw();
        return EditionAIPage._try(button, { url: local.url, scope: local.scope, model }).then(() => {
            // the button pressed may be gone: the keyboard goes to the choice
            if (document.activeElement === document.body) focusFor($('[name="ed-ai-choice"]:checked'), _byKeyboard());
        });
    },

    async _try(button, pick) {
        EditionAIPage._say('It is doing six small tasks with invented figures. Without a graphics card this takes several minutes.');
        await Edition.working(button, async () => {
            try {
                const r = await EditionAIPage._withKey('test', { url: pick.url, model: pick.model, scope: pick.scope });
                if (r.wants_key) { EditionAIPage._say(''); return; }
                EditionAIPage._say(r.sentence, r.insights && r.ask ? 'ok' : 'caution');
                await EditionAIPage.load();  // what it showed counts from now on
            } catch (err) { EditionAIPage._say(err.message, 'alert'); }
        });
    },

    // Its address is ours to keep; the provider and the model are upstream's.
    async use(button) {
        const pick = EditionAIPage._pick();
        const key = !EditionAIPage._keyed || EditionAIPage._keyed === pick.url ? EditionAIPage._key() : '';
        await Edition.working(button, async () => {
            const { off } = await API.put('/edition/ai', { local_url: pick.url, local_scope: pick.scope, ...(key ? { local_api_key: key } : {}) }, { readOnly: true });
            await EditionAIPage._provider('local', pick.model);
            await EditionAIPage.load();
            EditionAIPage._keyDone();
            toast(off ? 'Saved. AI is still off: press "Turn AI on again".' : `AI Insights and questions use ${pick.model} now`);
        });
    },

    // The key and the address are kept. "My Claude plan" stays the choice
    // only when no other AI is.
    async stop(button) {
        await Edition.working(button, async () => {
            await EditionAIPage._provider('', '');
            if (EditionAIPage._look !== 'claude') EditionAIPage._look = null;
            toast('Stopped. AI Insights and questions use no AI now');
            await EditionAIPage.load();
            // the button pressed is gone: the keyboard goes to the choices
            focusFor($('[name="ed-ai-choice"]:checked') || $('[name="ed-ai-choice"]'), _byKeyboard());
        });
    },

    // Upstream's settings, saved with what the key form holds, which a save
    // would empty.
    async _provider(provider, model) {
        const { cloudflare_account_id, worker_url, endpoint_url } = await API.get('/analytics/ai-config');
        await API.put('/analytics/ai-config', { provider, model, cloudflare_account_id, worker_url, endpoint_url });
    },
};

Edition.install('Settings, AI', () => {
    Edition.afterRender(SettingsPage, root => {
        Object.assign(EditionAIPage, { _look: null, _asked: false, _keyed: '', _changing: false, _found: [] });
        // Bank Feeds: the first of its group, and outside the Settings form
        const first = root.querySelector('.settings-section[data-group="connections"]');
        const t = document.createElement('template');
        t.innerHTML = EditionAIPage.section();
        first.before(t.content);
        root.querySelector('#settings-ai').hidden = true;
        root.querySelector('[data-choice="claude"]').append(root.querySelector('#settings-claude-code'));
    });
    const connections = SettingsPage.loadSwitchboard;
    SettingsPage.loadSwitchboard = () => Promise.all([EditionAIPage.load(), connections()]);
    const show = SettingsPage.showSetting;
    SettingsPage.showSetting = function (target, ...rest) {
        EditionAIPage.reveal(target);
        return show.call(this, target, ...rest);
    };
    // The key form offers the companies that take a key. When none of them
    // is in use, it starts at the company whose key is kept.
    const form = SettingsPage._renderAiConfig;
    SettingsPage._renderAiConfig = function (cfg) {
        cfg.providers = (cfg.providers || []).filter(p => p.key !== 'local');
        if (!cfg.provider || cfg.provider === 'local') Object.assign(cfg, { provider: cfg.api_key_provider || '', model: '', has_api_key: !!cfg.api_key_provider });
        // in the Settings form these were locked with the form
        return form.call(this, cfg).replace(/ data-admin(?=[\s>])/g, '$& data-write');
    };
    // where the chosen company gives out keys, in the open: it is the first step
    const follow = SettingsPage._aiHintFollow;
    SettingsPage._aiHintFollow = function (spec) {
        const link = $('#ed-ai-getkey');
        if (link) link.innerHTML = /^https:\/\//.test(spec.docs_url || '') ? ` (<a href="${escapeHtml(spec.docs_url)}" target="_blank" rel="noopener">open ${escapeHtml(spec.label)}</a>)` : '';
        return follow.call(this, spec);
    };
    // upstream's hint for a secret of one's own, in a person's words
    const wire = SettingsPage._wireAiConfig;
    SettingsPage._wireAiConfig = function (...args) {
        wire.apply(this, args);
        const plain = () => {
            const key = $('#ai-settings-key');
            if (/openssl/.test(key.placeholder)) key.placeholder = 'Paste the key here';
        };
        plain();
        // after upstream's own listener, which writes its hint again
        $('#ai-settings-provider').addEventListener('change', plain);
    };
    // saved by the key form's own buttons, or by "Use this AI": the person
    // stays on the part they are at
    window.addEventListener('slowbooks:books-changed', e => {
        if (!/^\/analytics\/ai-config/.test(e.detail?.path || '') || !$('#settings-edition-ai')) return;
        EditionAIPage._look = $('[name="ed-ai-choice"]:checked')?.value || null;
        EditionAIPage.load();
    });
    // the person was away at a terminal
    window.addEventListener('focus', () => {
        const part = $('.ed-ai-part[data-choice="claude"]');
        if (part && !part.hidden) EditionAI.again();
    });
});

/* Analytics: AI Insights and AI Analysis say where the words go, and one
   quiet line when no AI can be asked. */
Edition.install('the AI label on Analytics', () => {
    const page = AnalyticsPage;
    const render = page.render;
    page.render = async function (...args) {
        await EditionAIState.load();
        return render.apply(this, args);
    };
    const edit = (html, change) => {
        const t = document.createElement('template');
        t.innerHTML = html;
        change(t.content);
        return t.innerHTML;
    };
    // `made`: where the answer now shown was made, when that is not where
    // the next one goes
    const dress = (root, title, body, made) => {
        root.querySelector(title)?.insertAdjacentHTML('beforeend', EditionAIState.labelHtml());
        if (made && made !== EditionAIState.where()) root.querySelector('.ai-insights-meta, .ai-actions-meta')?.insertAdjacentHTML('beforeend', EditionAIState.labelHtml(made));
        const quiet = EditionAIState.quietHtml();
        if (!quiet) return;
        const empty = root.querySelector(body);
        if (empty) empty.outerHTML = quiet;
        else root.querySelector(title)?.insertAdjacentHTML('afterend', quiet);
    };
    const panel = page._aiPanelHtml;
    page._aiPanelHtml = function () {
        return edit(panel.call(this), root => dress(root, '.ai-insights-title', '.ai-insights-empty', this.state.aiInsights && this.state.aiInsights._where));
    };
    const actions = page._aiActionsHtml;
    page._aiActionsHtml = function () {
        // upstream shows the provider's key here, and its name on AI Insights
        const said = this.state.aiActionResult;
        const maker = said && ((EditionAIState.now || {}).providers || []).find(p => p.key === said.provider);
        if (maker) said.provider = maker.label;
        return edit(actions.call(this), root => {
            dress(root, '.ai-actions-title', '.ai-actions-empty', this.state.aiActionResult && this.state.aiActionResult._where);
            if (EditionAIState.now && EditionAIState.now.off) root.querySelectorAll('.ai-actions-form select, .ai-actions-form button').forEach(el => { el.disabled = true; });
        });
    };
    const built = page._buildHtml;
    page._buildHtml = function (...args) {
        return edit(built.apply(this, args), root => {
            const run = root.querySelector('#analytics-ai-run');
            if (run && EditionAIState.now && EditionAIState.now.off) { run.disabled = true; run.title = 'All AI is turned off'; }
        });
    };
    const again = that => {
        that._updateAiPanel();
        that._updateAiActionsPanel();
        const run = $('#analytics-ai-run');
        if (run) run.disabled = !!(EditionAIState.now && EditionAIState.now.off);
    };
    const mark = (run, kept) => async function (...args) {
        if (!await EditionAIState.asShown()) { again(this); return; }
        await run.apply(this, args);
        const said = this.state[kept];
        if (!said || said._where) return;
        // where it was made is the server's to say
        said._where = said.where_text || EditionAIState.where();
        if (said._where !== EditionAIState.where()) { await EditionAIState.load(); again(this); }
    };
    page._runAiInsights = mark(page._runAiInsights, 'aiInsights');
    page._runAiAction = mark(page._runAiAction, 'aiActionResult');
});

/* The box on the Inbox: a wish that is prepared as cards, or a question about
   the books. Answers are kept in this window only; the cards are the
   Inbox's own, and what is said of them here is read from there. */
const EditionAsk = {
    // newest first: {n, q, a, used, where_text, as_of, wish, cards, asks,
    // stopped, answered} or {n, q, error}
    _said: [],
    _n: 0,
    _draft: '',
    _other: '',     // half an answer to a question asked back
    _asking: null,  // the text being worked on
    _claude: false, // Claude Code is connected, as far as the Inbox asked

    async load() {
        const s = await EditionAIState.load();
        if (!s || s.off || s.provider || !App.isAdmin()) return;
        const r = await API.revalidate('/edition/connections');
        EditionAsk._claude = r.status === 200 && Object.keys(r.body || {}).length > 0;
    },

    // Whether what is typed here can become cards: the server's word on the
    // AI, and somebody who decides in an Inbox that takes them.
    _prepares() {
        return !!(EditionAIState.now && EditionAIState.now.prepares) && !App.isLocked() && !EditionInbox._limits.paused;
    },

    html() {
        if (App.isReadOnly()) return '';
        return EditionAIState.now ? `<div id="ed-asking">${EditionAsk._boxHtml(EditionAIState.now)}</div>` : '';
    },

    _boxHtml(s) {
        if (s.off || !s.ready) {
            // nothing was ever connected: only an administrator can change
            // that, and one who chose Claude Code has
            const quiet = s.off || s.provider || (App.isAdmin() && !EditionAsk._claude) ? EditionAIState.quietHtml() : '';
            return quiet + EditionAsk._answersHtml();
        }
        const may = EditionAsk._prepares();
        // a role and the pause have a line of their own on this page
        const why = may || App.isLocked() || EditionInbox._limits.paused ? '' : s.prepares_why || '';
        return `<form id="ed-ask" class="ed-ask" data-readonly-ok onsubmit="EditionAsk.ask(event)">
                <label for="ed-question">${may ? 'Tell the assistant, or ask' : 'Ask about your books'}</label>
                <textarea id="ed-question" rows="1" data-readonly-ok maxlength="2000" required autocomplete="off" placeholder="${may ? Terms.text('Invoice Miller 3 hours of consulting') : 'What did we spend on fuel last month?'}" onkeydown="EditionAsk.key(event)" oninput="EditionAsk._draft = this.value; EditionAsk._grow()">${escapeHtml(EditionAsk._draft)}</textarea>
                <button type="submit" class="btn btn-secondary" data-readonly-ok${EditionAsk._asking ? ' disabled' : ''}>${may ? 'Go' : 'Ask'}</button>
                ${EditionAIState.labelHtml()}
            </form>${why ? `<p class="ed-lead ed-ask__why">${escapeHtml(why)} <a href="#/settings" data-admin data-write onclick="EditionAIState.toSettings()">AI settings</a></p>` : ''}${EditionAsk._answersHtml()}`;
    },

    // Several lines pasted in stay several lines: they say what belongs together.
    key(e) {
        if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
        e.preventDefault();
        e.target.form.querySelector('[type="submit"]').click();
    },

    _grow() {
        const box = $('#ed-question');
        if (!box) return;
        box.style.height = '';
        if (box.scrollHeight > box.clientHeight) box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
    },

    // The box as it has to be now: another AI, or the pause.
    redraw() {
        const box = $('#ed-asking');
        if (!box) return;
        box.innerHTML = EditionAsk._boxHtml(EditionAIState.now);
        EditionAsk._grow();
    },

    _answersHtml() { return `<div id="ed-answers" aria-live="polite">${EditionAsk._listHtml()}</div>`; },

    _listHtml() {
        const { _said, _asking } = EditionAsk;
        const slow = EditionAIState.now && EditionAIState.now.provider === 'local' ? ' This can take a few minutes.' : '';
        const wait = _asking ? `<article class="ed-answer"><h3>${escapeHtml(_asking)}</h3><p>${EditionAsk._prepares() ? 'Working on it…' : 'Looking in your books…'}${slow}</p></article>` : '';
        return wait + _said.map(EditionAsk._answerHtml).join('')
            + (_said.length && !_asking ? '<p class="ed-meta">AI can be wrong. Check a figure before you rely on it. <button type="button" class="btn btn-sm btn-secondary" data-readonly-ok onclick="EditionAsk.clear()">Clear the answers</button></p>' : '');
    },

    _answerHtml(r) {
        const page = html => `<article class="ed-answer" data-n="${r.n}"><h3>${escapeHtml(r.q)}</h3>${html}</article>`;
        if (r.error) return page(`<p class="ed-why">${escapeHtml(r.error)}</p>`);
        const looked = [...new Set((r.used || []).map(u => u.words).filter(Boolean))].join('; ');
        const more = (r.stopped ? `<p class="ed-why">${escapeHtml(r.stopped)}</p>` : '') + EditionAsk._cardsHtml(r) + (r.left ? `<p class="ed-why">${escapeHtml(r.left)}</p>` : '') + EditionAsk._backHtml(r);
        return page(`${r.a || !more ? EditionAsk.text(r.a) : ''}${more}
            <p class="ed-meta">${looked ? `Looked at: ${escapeHtml(looked)}. ` : ''}${r.as_of ? `As of ${formatDate(String(r.as_of).slice(0, 10))}. ` : ''}${EditionAIState.labelHtml(r.where_text)}</p>`);
    },

    // The cards themselves, from the Inbox: never what the AI says of them.
    _cardsHtml(r) {
        if (!r.cards.length) return '';
        const now = r.cards.map(c => ({ ...c, ...EditionInbox._known.get(c.ref) }));
        const open = now.filter(c => !c.gone).length;
        const cards = n => `${n} card${n === 1 ? '' : 's'}`;
        const head = !open ? `Prepared: ${cards(now.length)}. You decided ${now.length === 1 ? 'it' : 'all of them'}.`
            : `Prepared, not entered yet: ${open === now.length ? cards(open) : `${open} of ${cards(now.length)}`}`;
        return `<div class="ed-prepared"><h4>${head}</h4>
            <ul>${now.map(c => {
                const at = `#/inbox/${escapeHtml(c.ref)}`;
                const state = c.gone ? 'Decided' : c.state === 'ready' ? 'Ready' : `Needs you: ${c.reason || 'look at it before you decide.'}`;
                return `<li><a href="${at}" onclick="return App.openOver(event, this.getAttribute('href'))">${escapeHtml(c.title)}</a> <span class="${c.gone || c.state === 'ready' ? 'ed-meta' : 'ed-why'}">${escapeHtml(state)}</span></li>`;
            }).join('')}</ul>
            ${open ? `<button type="button" class="btn btn-primary" onclick="EditionAsk.look(${r.n})">Look at ${open === 1 ? 'it' : 'them'}</button>` : ''}</div>`;
    },

    // A question asked back can be answered once, on the newest of them.
    _open() { return EditionAsk._said.find(r => r.asks && !r.answered); },

    _backHtml(r) {
        if (!r.asks) return '';
        const { question, choices } = r.asks;
        const said = `<p id="ed-back-${r.n}" class="ed-back"><strong>${escapeHtml(question)}</strong></p>`;
        if (r !== EditionAsk._open()) return said;
        const off = EditionAsk._asking ? ' disabled' : '';
        return `${said}<form class="ed-ask ed-ask--back" onsubmit="EditionAsk.answer(event)">
                ${choices && choices.length ? `<div class="ed-choices" role="group" aria-labelledby="ed-back-${r.n}">${choices.map((c, n) => `<button type="button" class="btn btn-secondary"${off} onclick="EditionAsk.choose(${n})">${escapeHtml(String(c).slice(0, 80))}</button>`).join('')}</div>` : ''}
                <label for="ed-other">${choices && choices.length ? 'Or another answer' : 'Your answer'}</label>
                <input type="text" id="ed-other" maxlength="2000" required autocomplete="off" aria-describedby="ed-back-${r.n}" value="${escapeHtml(EditionAsk._other)}" oninput="EditionAsk._other = this.value">
                <button type="submit" class="btn btn-secondary"${off}>Answer</button></form>`;
    },

    // Paragraphs, "-" lists and **bold**. The rest of what an AI writes stays
    // the characters it is: no link, picture or HTML comes out of an answer.
    text(answer) {
        const bold = s => escapeHtml(s).replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        let html = '';
        let items = [];
        const close = () => { if (items.length) html += `<ul>${items.map(i => `<li>${i}</li>`).join('')}</ul>`; items = []; };
        for (const raw of String(answer || '').split(/\r?\n/)) {
            const line = raw.trim();
            const item = line.match(/^[-*]\s+(.*)$/);
            if (item) { items.push(bold(item[1])); continue; }
            close();
            // a heading is a bold line
            const head = line.match(/^#{1,6}\s+(.*)$/);
            if (line) html += head ? `<p><strong>${escapeHtml(head[1].replace(/\*\*/g, ''))}</strong></p>` : `<p>${bold(line)}</p>`;
        }
        close();
        return html || '<p>The AI gave no answer. Ask in other words.</p>';
    },

    // Drawn where the page now is: it may have been drawn again, or left,
    // while the AI was answering.
    _draw() {
        const list = $('#ed-answers');
        if (list) list.innerHTML = EditionAsk._listHtml();
        const button = $('#ed-ask button[type="submit"]');
        if (button) button.disabled = !!EditionAsk._asking;
    },

    // A card was decided: only the answer it stands under is drawn again, so
    // that no other is read out once more.
    follow() {
        for (const r of EditionAsk._said) {
            const now = r.cards && r.cards.length ? $(`#ed-answers [data-n="${r.n}"] .ed-prepared`) : null;
            const html = now && EditionAsk._cardsHtml(r);
            const t = document.createElement('template');
            t.innerHTML = html || '';
            if (html && t.innerHTML !== now.outerHTML) now.replaceWith(t.content);
        }
    },

    look(n) {
        const { cards } = EditionAsk._said.find(r => r.n === n);
        const open = i => cards.some(c => c.ref === i.ref) && !(EditionInbox._known.get(i.ref) || {}).gone;
        const first = EditionInbox._order.find(open) || cards.find(open);
        if (first) App.openOver(null, `#/inbox/${first.ref}`);
    },

    ask(e) {
        e.preventDefault();
        return EditionAsk._send($('#ed-question').value.trim());
    },

    answer(e) {
        e.preventDefault();
        return EditionAsk._send($('#ed-other').value.trim(), EditionAsk._open());
    },

    choose(n) {
        const back = EditionAsk._open();
        return EditionAsk._send(back.asks.choices[n], back);
    },

    // What was answered before, for the AI: without what it only pointed at.
    _told: r => [r.a, r.stopped, r.left, r.asks && r.asks.question].filter(Boolean).join('\n').slice(0, 10000) || 'No answer.',

    // `back`: the question of the AI's that this answers. Only then does the
    // wish it belongs to go along: a new wish begins with nothing said.
    async _send(question, back = null) {
        if (!question || EditionAsk._asking) return;
        const history = EditionAsk._said.filter(r => !r.error).slice(0, 6).reverse().map(r => ({ q: r.q, a: EditionAsk._told(r) }));
        EditionAsk._asking = question;
        EditionAsk._draw();
        if (!await EditionAIState.asShown()) {
            EditionAsk._asking = null;
            EditionAsk.redraw();
            ($(back ? '#ed-other' : '#ed-question') || $('#content')).focus({ preventScroll: true });
            return;
        }
        let said;
        try {
            const r = await API.post('/edition/ask', { question, history, ...(back ? { wish: back.wish } : {}) }, { readOnly: true });
            said = { q: question, a: r.answer || '', used: r.used, where_text: r.where_text, as_of: r.as_of, wish: r.wish, cards: r.cards || [], asks: r.asks || null, stopped: r.stopped, left: r.left };
            if (back) {
                back.answered = true;
                EditionAsk._other = '';
            } else if (EditionAsk._draft.trim() === question) {
                EditionAsk._draft = '';
                if ($('#ed-question')) { $('#ed-question').value = ''; EditionAsk._grow(); }
            }
        } catch (err) {
            // the request helper's own words for "too many" are a program's
            said = { q: question, error: /^Rate limit/.test(err.message) ? 'That was a lot of questions. Wait a minute, then ask again.' : err.message };
            if (back && err.status === 404) back.answered = true;  // that wish is finished, and the sentence says so
            EditionInbox.count();  // the line may be what was lost, and not the cards
        }
        said.n = EditionAsk._n += 1;
        EditionAsk._asking = null;
        EditionAsk._said.unshift(said);
        const at = document.activeElement;
        EditionAsk._draw();
        // the button pressed is gone, and a question asked back wants an answer
        if (said.asks && !EditionAsk._draft && (!at || !at.isConnected || at === document.body || at.id === 'ed-question')) $('#ed-other')?.focus({ preventScroll: true });
        else if (back && (!at || at === document.body)) ($('#ed-other') || $('#ed-question'))?.focus({ preventScroll: true });
        if (said.cards && said.cards.length) await EditionInbox.prepared();
    },

    clear() {
        EditionAsk._said = [];
        EditionAsk._other = '';
        EditionAsk._draw();
        const box = $('#ed-question');
        if (box) box.focus();
    },
};
window.EditionAsk = EditionAsk;
