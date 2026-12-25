/* What the Beeon.net edition adds to the screens. Loaded after app.js, so
   upstream's own files stay as they were written: this one adds to their
   objects and swaps the few parts of a page that are ours. */

const Edition = {
    // `change(root)` works on the page's HTML before it is shown.
    afterRender(page, change) {
        const render = page.render;
        page.render = async function (...args) {
            const html = await render.apply(this, args);
            if (typeof html !== 'string') return html;
            const t = document.createElement('template');
            t.innerHTML = html;
            change(t.content);
            return t.innerHTML;
        };
    },
};

/* Settings, Connections: AI assistant (Claude Code). It takes the place of
   upstream's section, whose relay this edition does not use. */
const EditionAI = {
    LABEL: 'AI assistant (Claude Code)',

    section() {
        return `<div class="settings-section" data-group="connections" id="settings-claude-code" data-admin hidden role="group" aria-labelledby="settings-h-claude-code">
            <div class="settings-h-row"><h3 id="settings-h-claude-code">AI assistant (Claude Code)</h3>${hintList('AI assistant (Claude Code)', [
                { id: 'settings-claude-code-help', text: `Lets Claude Code on this computer work this company's books, signed in with your own Claude plan.
                It connects straight to PraxeumBooks: no service in between, and no port is opened to the internet.
                PraxeumBooks makes an <strong>API token</strong> for it. Claude can do only what that token's role allows,
                never settings, users or backups, and every change is in the audit log as <code>token:AI assistant (Claude Code)</code>.
                If it may make changes, Claude Code asks you before each one, and a yes there posts at once.
                Tax IDs, Social Security numbers and bank account numbers are hidden from it, and it cannot open files such as PDFs or backups.
                What Claude reads from the books goes to Anthropic, under your own agreement with them.` },
                { id: 'settings-claude-code-how', text: `Install Claude Code and sign in once. Press Connect, copy the command, paste it into a terminal
                (PowerShell on Windows) and press Enter. Then start <code>claude</code> and ask, for example,
                "Which invoices are overdue?" PraxeumBooks must be open. The connection works in this company only;
                for a second company, connect there too and put another name in place of <code>praxeumbooks</code> in its command.` },
            ])}</div>
            <div id="claude-code-state" aria-live="polite" style="font-size:12px;"></div>
            <div id="claude-code-reveal" class="edition-once" hidden>
                <strong>Paste this into a terminal now. It holds the token and is shown only once:</strong>
                <div><code id="claude-code-command"></code>
                    <button type="button" class="btn btn-sm btn-secondary" onclick="EditionAI.copyCommand()">Copy</button></div>
            </div>
        </div>`;
    },

    async load() {
        const section = $('#settings-claude-code');
        if (!section) return;
        try {
            // the list is an administrator's: anyone else is refused here
            const tokens = await API.get('/tokens');
            $('#claude-code-state').innerHTML = EditionAI.html(tokens);
            SettingsPage._showSection(section, true);
        } catch (e) { /* not an administrator: the section stays hidden */ }
    },

    html(tokens) {
        const live = tokens.filter(t => t.is_active && t.label.startsWith(EditionAI.LABEL));
        const rows = live.map(t => {
            const can = t.role === 'readonly' ? 'can only read' : 'can read and make changes';
            const used = t.last_used_at ? `last used ${formatDate(t.last_used_at)}` : 'not used yet';
            const gone = t.maker_gone
                ? ' It no longer works: the administrator who made it is no longer an administrator of this company.' : '';
            return `<p style="margin:0 0 8px;"><strong>${escapeHtml(t.label)}</strong> is connected: it ${can}, ${used}.${gone}
                <button type="button" class="btn btn-sm btn-secondary" aria-label="Disconnect ${escapeHtml(t.label)}" onclick="EditionAI.disconnect(${t.id})">Disconnect</button></p>`;
        }).join('');
        return `${rows}
            <label for="claude-code-role">Claude may</label>
            <select id="claude-code-role" aria-describedby="settings-claude-code-help">
                <option value="readonly">only read (reports and lookups)</option>
                <option value="bookkeeper">read and make changes (bookkeeper)</option>
            </select>
            <button type="button" class="btn btn-primary" onclick="EditionAI.connect()">${live.length ? 'Connect again' : 'Connect Claude Code'}</button>`;
    },

    // The command Claude Code takes: this page's own address, the token, and,
    // on a server that keeps several companies, the company it is for.
    command(origin, token, companyFile) {
        const company = companyFile ? ` --header "X-PraxeumBooks-Company: ${companyFile}"` : '';
        return `claude mcp add --scope user --transport http praxeumbooks ${origin}/api/mcp --header "Authorization: Bearer ${token}"${company}`;
    },

    async _company() {
        const status = await API.get('/auth/status');
        if (!Array.isArray(status.companies) || status.companies.length < 2) return '';
        const me = await API.get('/whoami');
        return String((me && me.company_file) || '');
    },

    async connect() {
        const role = $('#claude-code-role').value;
        try {
            // a name is used once for good, revoked tokens included
            const taken = new Set((await API.get('/tokens')).map(t => t.label));
            let label = EditionAI.LABEL;
            for (let n = 2; taken.has(label); n += 1) label = `${EditionAI.LABEL} ${n}`;
            const company = await EditionAI._company();
            const made = await API.post('/tokens', { label, role });
            $('#claude-code-command').textContent = EditionAI.command(window.location.origin, made.token, company);
            $('#claude-code-reveal').hidden = false;
            EditionAI.load();
            SettingsPage.loadApiTokens();
        } catch (err) { toast(err.message, 'error'); }
    },

    copyCommand() {
        const el = $('#claude-code-command');
        return copyToClipboard(el ? el.textContent : '', 'Command', el);
    },

    async disconnect(id) {
        if (!confirm('Disconnect Claude Code? Its token stops working at once.')) return;
        try {
            await API.put(`/tokens/${id}`, { is_active: false });
            $('#claude-code-reveal').hidden = true;
            toast('Disconnected. To remove it from Claude Code too, run: claude mcp remove --scope user praxeumbooks');
            EditionAI.load();
            SettingsPage.loadApiTokens();
        } catch (err) { toast(err.message, 'error'); }
    },
};

Edition.afterRender(SettingsPage, root => {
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
            'Make a read-only one for a program that only reports.');
    }
});
// The page asks for its connection's state here; ours is the one it shows.
SettingsPage.loadSwitchboard = () => EditionAI.load();
