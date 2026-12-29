/* What the Beeon.net edition adds to the screens. Loaded after app.js, so
   upstream's own files stay as they were written: this one adds to their
   objects and swaps the few parts of a page that are ours. */

const Edition = {
    // Each addition by itself: one an update of upstream's has broken is
    // told to the console and does not take the others with it.
    install(what, work) {
        try { work(); } catch (err) { console.error(`PraxeumBooks could not add ${what}`, err); }
    },

    // `change(root)` works on the page's HTML before it is shown.
    afterRender(page, change) {
        const render = page.render;
        page.render = async function (...args) {
            const html = await render.apply(this, args);
            if (typeof html !== 'string') return html;
            const t = document.createElement('template');
            t.innerHTML = html;
            // a page of upstream's that has changed is shown as it is
            try { change(t.content); } catch (err) { console.error('PraxeumBooks could not add its part to a page', err); return html; }
            return t.innerHTML;
        };
    },

    // One press at a time for this button; what goes wrong is said.
    async working(button, work) {
        const words = button.textContent;
        button.disabled = true;
        button.textContent = 'Working…';
        try { await work(); } catch (err) { toast(err.message, 'error'); }
        button.disabled = false;
        button.textContent = words;
    },
};

/* Settings, Connections: AI assistant (Claude Code). It takes the place of
   upstream's section, whose relay this edition does not use. */
const EditionAI = {
    LABEL: 'AI assistant (Claude Code)',
    live: false,  // a connection is there, as far as this sign-in may know
    may: false,  // this sign-in may connect one: the server let it read the list
    call: 'claude',  // how Claude Code is started on this computer (claude_code.py)

    section() {
        return `<div class="settings-section" data-group="connections" id="settings-claude-code" data-admin hidden role="group" aria-labelledby="settings-h-claude-code">
            <div class="settings-h-row"><h3 id="settings-h-claude-code">AI assistant (Claude Code)</h3>${hintList('AI assistant (Claude Code)', [
                { id: 'settings-claude-code-help', text: `Lets Claude Code on this computer work this company's books, signed in with your own Claude plan.
                It connects straight to PraxeumBooks: no service in between, and no port is opened to the internet.
                PraxeumBooks makes an <strong>API token</strong> for it. Claude never changes your books by itself.
                If you let it prepare work, what it prepares waits in your <a href="#/inbox">Inbox</a> until a person here says yes,
                and is then entered under that person's name.
                It sees the receipts and bills in your Inbox as pictures, and keeps a copy of each one it looked at on this computer.
                Tax IDs, Social Security numbers and bank account numbers in your books are hidden from it. In those pictures PraxeumBooks covers the ones it can find.
                It cannot open other files, such as backups.
                What Claude reads from the books goes to Anthropic, under your own agreement with them.` },
                { id: 'settings-claude-code-how', text: `Install Claude Code and sign in once. Press Connect, copy the command, paste it into a terminal
                (PowerShell on Windows) and press Enter. Then start <code>claude</code> and ask, for example,
                "Which ${T('invoices')} are overdue?" PraxeumBooks must be open. The connection works in this company only;
                for a second company, connect there too and put another name in place of <code>praxeumbooks</code> in its command.` },
            ])}</div>
            <div id="claude-code-state" aria-live="polite" style="font-size:12px;"></div>
            <div id="claude-code-reveal" class="edition-once" hidden>
                <strong>Paste this into a terminal now. It holds the token and is shown only once:</strong>
                <div><code id="claude-code-command"></code>
                    <button type="button" class="btn btn-sm btn-secondary" onclick="EditionAI.copyCommand()">Copy</button></div>
                <p id="claude-code-again" hidden>If it says praxeumbooks already exists, run this first, then paste the command again:
                    <code>claude mcp remove --scope user praxeumbooks</code></p>
            </div>
        </div>`;
    },

    async load() {
        const section = $('#settings-claude-code');
        if (!section) return;
        try {
            // the list is an administrator's: anyone else is refused here
            const [tokens, may] = await Promise.all([API.get('/tokens'), API.get('/edition/connections')]);
            EditionAI.may = true;
            EditionAI.live = tokens.some(t => may[t.id] && !t.maker_gone);
            EditionAI._show($('#claude-code-state'), EditionAI.html(tokens, may));
            SettingsPage._showSection(section, true);
            EditionAIPage.draw();
        } catch (e) { /* not an administrator: the section stays hidden */ }
    },

    // What it says, and the four lines above it, are of the same moment.
    async again() {
        EditionAIPage._asked = false;
        await EditionAI.load();
        EditionAIPage.draw();  // for who may not read the list
    },

    // Unchanged: nothing is drawn. A choice not pressed yet, and the
    // keyboard's place, outlive a change.
    _show(state, html) {
        if (state.dataset.was === html) return;
        const chosen = $('#claude-code-may') && $('#claude-code-may').value;
        const held = state.contains(document.activeElement) ? document.activeElement.outerHTML : '';
        state.innerHTML = html;
        state.dataset.was = html;
        if (chosen) $('#claude-code-may').value = chosen;
        const same = held && [...state.querySelectorAll('button, select')].find(el => el.outerHTML === held);
        if (same) same.focus({ preventScroll: true });
    },

    // `may`: {token id: "propose" or "read"}, as the server enforces it
    html(tokens, may) {
        const live = tokens.filter(t => may[t.id]);
        const rows = live.map(t => {
            const name = escapeHtml(t.label);
            const reads = may[t.id] === 'read';
            const used = t.last_used_at ? `last used ${formatDate(t.last_used_at)}` : 'not used yet';
            const gone = t.maker_gone
                ? ' It no longer works: the administrator who made it is no longer an administrator of this company.' : '';
            return `<p class="ed-connection"><strong>${name}</strong> is connected: it ${reads ? 'only reads' : 'reads and prepares work for your Inbox'}, ${used}.${gone}
                <button type="button" class="btn btn-sm btn-secondary" aria-label="${reads ? 'Let it prepare work' : 'Let it only read'}: ${name}" onclick="EditionAI.let(${Number(t.id)}, '${reads ? 'propose' : 'read'}')">${reads ? 'Let it prepare work' : 'Let it only read'}</button>
                <button type="button" class="btn btn-sm btn-secondary" aria-label="Disconnect ${name}" onclick="EditionAI.disconnect(${Number(t.id)})">Disconnect</button></p>`;
        }).join('');
        return `${rows}
            <label for="claude-code-may">Claude may</label>
            <select id="claude-code-may" data-no-search aria-describedby="settings-claude-code-help">
                <option value="read">only read</option>
                <option value="propose">read and prepare work for my Inbox</option>
            </select>
            <button type="button" class="btn btn-primary" onclick="EditionAI.connect()">${live.length ? 'Connect again' : 'Connect Claude Code'}</button>`;
    },

    async let(id, scope) {
        try {
            await API.put(`/edition/connections/${Number(id)}`, { scope }, { readOnly: true });
            toast(scope === 'read' ? 'It only reads now' : 'It may prepare work now. You say yes to it in the Inbox.');
        } catch (err) { toast(err.message, 'error'); }
        await EditionAI.again();
        SettingsPage.loadApiTokens();
    },

    // The command Claude Code takes: this page's own address, the token, and,
    // on a server that keeps several companies, the company it is for.
    command(origin, token, companyFile) {
        const company = companyFile ? ` --header "X-PraxeumBooks-Company: ${companyFile}"` : '';
        return `${EditionAI.call} mcp add --scope user --transport http praxeumbooks ${origin}/api/mcp --header "Authorization: Bearer ${token}"${company}`;
    },

    async _company() {
        const status = await API.get('/auth/status');
        if (!Array.isArray(status.companies) || status.companies.length < 2) return '';
        const me = await API.get('/whoami');
        return String((me && me.company_file) || '');
    },

    async connect() {
        const scope = $('#claude-code-may').value;
        try {
            // a name is used once for good, revoked tokens included
            const taken = new Set((await API.get('/tokens')).map(t => t.label));
            let label = EditionAI.LABEL;
            for (let n = 2; taken.has(label); n += 1) label = `${EditionAI.LABEL} ${n}`;
            const company = await EditionAI._company();
            // always a token that only reads: what it may prepare is said by
            // the connection, so a step that fails leaves it reading
            const made = await API.post('/tokens', { label, role: 'readonly' });
            $('#claude-code-command').textContent = EditionAI.command(window.location.origin, made.token, company);
            $('#claude-code-again code').textContent = `${EditionAI.call} mcp remove --scope user praxeumbooks`;
            // this company was connected before, so Claude Code may hold the old
            // token under the same name. Not said to a company connecting for the
            // first time: the name may be another company's.
            $('#claude-code-again').hidden = !taken.has(EditionAI.LABEL);
            $('#claude-code-reveal').hidden = false;
            if (scope === 'propose') await API.put(`/edition/connections/${Number(made.id)}`, { scope }, { readOnly: true }).catch(err => toast(`It can only read for now. ${err.message}`, 'error'));
            EditionAI.again();
            SettingsPage.loadApiTokens();
        } catch (err) { toast(err.message, 'error'); }
    },

    copyCommand() {
        const el = $('#claude-code-command');
        return copyToClipboard(el ? el.textContent : '', 'Command', el);
    },

    async disconnect(id) {
        if (!await askConfirm('Disconnect Claude Code? Its token stops working at once.', { danger: true })) return;
        try {
            await API.put(`/tokens/${id}`, { is_active: false });
            $('#claude-code-reveal').hidden = true;
            toast('Disconnected. To remove it from Claude Code too, run: ' + EditionAI.call + ' mcp remove --scope user praxeumbooks');
            EditionAI.again();
            SettingsPage.loadApiTokens();
        } catch (err) { toast(err.message, 'error'); }
    },
};

Edition.install('Settings, AI assistant', () => Edition.afterRender(SettingsPage, root => {
    const theirs = root.querySelector('#settings-switchboard');
    // the comment above their section is about their relay
    for (let n = theirs && theirs.previousSibling; n && n.nodeType !== 1; n = theirs.previousSibling) n.remove();
    const ours = document.createElement('template');
    ours.innerHTML = EditionAI.section();
    if (theirs) theirs.replaceWith(ours.content);
    else root.querySelector('.settings-section[data-group="connections"]')?.before(ours.content);
    // API Tokens' note tells what a program of upstream's asks for.
    for (const p of root.querySelectorAll('.hint-list-lead')) {
        if (!p.innerHTML.includes('sbplive')) continue;
        p.innerHTML = p.innerHTML.replace(/A bookkeeper token is\s+what <code>sbplive[\s\S]*?only reports\./,
            'Make a read-only one for a program that only reports. A program with any other token enters things into your books by itself, limited to a pack or not. To have an assistant ask you first, connect it under Connections, AI.');
    }
}));
// The page asks for its connection's state here; ours is the one it shows.
Edition.install('the AI assistant state', () => { SettingsPage.loadSwitchboard = () => EditionAI.load(); });

/* Interoperability: the balances of the QuickBooks lists and the transactions
   behind them, both in the books (app/edition/quickbooks.py). Said above what
   the file brings, and asked again at Import: that button sits above the
   result, and below the list of problems. */
const EditionQuickBooks = {
    BEFORE: 'This would count the same money twice.',  // how the server's two sentences begin
    AFTER: 'The same money is in your books twice now.',
    _ask: {},  // per place: the last look at this file said so

    said(result) {
        return (result.warnings || []).find(w => w.startsWith(EditionQuickBooks.BEFORE) || w.startsWith(EditionQuickBooks.AFTER)) || '';
    },

    // `show` draws a result into the box `out`; the sentence goes on top of it.
    draws(show, out, place) {
        return function (result, ...rest) {
            const said = EditionQuickBooks.said(result);
            EditionQuickBooks._ask[place] = said.startsWith(EditionQuickBooks.BEFORE);
            if (place === 'lists') document.querySelector('#iif-validation-result .ed-twice')?.remove();  // it speaks of before
            const answer = show.call(this, said ? { ...result, warnings: result.warnings.filter(w => w !== said) } : result, ...rest);
            if (said) $(out)?.insertAdjacentHTML('afterbegin', `<p class="ed-twice" role="alert">${escapeHtml(said)}</p>`);
            return answer;
        };
    },

    asks(send, place) {
        return async function (...args) {
            if (EditionQuickBooks._ask[place] && !await askConfirm(
                place === 'lists'
                    ? 'The balances in this file are in your books already, as transactions. Import anyway? Then void "Opening balances (IIF import)" on Journal Entries right after.'
                    : 'The opening balances from your QuickBooks lists are still in your books, so this money would count twice. Import anyway? Then void "Opening balances (IIF import)" on Journal Entries right after.',
                { danger: true })) return undefined;
            return send.apply(this, args);
        };
    },
};
Edition.install('the QuickBooks import warning', () => {
    const { draws, asks } = EditionQuickBooks;
    IIFPage._showQbResult = draws(IIFPage._showQbResult, '#qbcsv-import-result', 'report');
    IIFPage._showProblems = draws(IIFPage._showProblems, '#qbcsv-import-result', 'report');
    IIFPage._showValidationReport = draws(IIFPage._showValidationReport, '#iif-validation-result', 'lists');
    IIFPage._showImportResult = draws(IIFPage._showImportResult, '#iif-import-result', 'lists');
    IIFPage.importQbReportCsv = asks(IIFPage.importQbReportCsv, 'report');
    IIFPage.importReviewed = asks(IIFPage.importReviewed, 'report');
    IIFPage.importFile = asks(IIFPage.importFile, 'lists');
});
