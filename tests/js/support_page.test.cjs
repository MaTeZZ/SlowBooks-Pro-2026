// Contact support opens the Beeon.net page and sends nothing itself.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('Contact support opens the Beeon.net page in a new window', () => {
    const js = fs.readFileSync(path.join(__dirname, '../../app/static/js/support.js'), 'utf8');
    const opened = [];
    const window = { open: (...args) => { opened.push(args); return null; } };
    vm.runInNewContext(js, { window });
    window.SupportPage.open();
    assert.deepEqual(opened, [['https://beeon.net/craft/', '_blank', 'noopener']]);
    assert.ok(!/mailto:|slowbookspro/.test(js));
});
