/**
 * Contact support: opens the Beeon.net page in the system browser.
 *
 * The app sends nothing: no message, no log and no details of the books go
 * along. In the desktop window, desktop_shim.js hands the address to the
 * launcher, which opens it in the user's own browser.
 */
const SupportPage = {
    SUPPORT_URL: 'https://beeon.net/craft/',

    open() {
        window.open(SupportPage.SUPPORT_URL, '_blank', 'noopener');
    },
};

window.SupportPage = SupportPage;
