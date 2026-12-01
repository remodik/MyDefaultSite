(() => {
    const { hostname, protocol } = window.location;
    const octets = hostname.split('.');
    const isIPv4 = octets.length === 4 && octets.every((octet) => /^\d{1,3}$/.test(octet) && Number(octet) <= 255);
    const isLocal = hostname === 'localhost' || hostname === '[::1]' || isIPv4;
    const existing = window.APP_CONFIG ?? {};
    window.APP_CONFIG = Object.freeze({
        ...existing,
        API_URL: existing.API_URL ?? (isLocal ? `${protocol}//${hostname}:8001` : 'https://licensing.remod3.ru'),
        GOOGLE_CLIENT_ID: existing.GOOGLE_CLIENT_ID ?? document.currentScript?.dataset.googleClientId ?? '',
    });
})();
