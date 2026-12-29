/* The Month end page. */
const EditionMonth = {
    read: month => API.get(`/edition/month/${encodeURIComponent(month)}`),
};
