// Track page view
function trackPageView() {
    var page = window.location.pathname;
    var projectId = getProjectId();
    var eventName = 'page_view';
    if (page === '/discover') eventName = 'discover_view';
    if (projectId) eventName = 'project_view';
    trackEvent(eventName, projectId);
}

function trackEvent(eventName, projectId, options) {
    // Strict validation - never send invalid events. The allowlist is
    // generated from backend/app/routes_analytics.py CLIENT_TRACKABLE_EVENTS
    // so the two sides cannot drift; see static/analytics_events.js.
    // Server-authoritative outcomes are intentionally absent and are recorded
    // only by trusted backend code.
    var CLIENT_TRACKABLE_EVENTS = window.CRITIQUE_VALID_ANALYTICS_EVENTS || [];
    if (!eventName || CLIENT_TRACKABLE_EVENTS.indexOf(eventName) === -1) {
        return; // Silently skip invalid events
    }
    var url = '/api/analytics/track?event_name=' + encodeURIComponent(eventName);
    if (projectId && !isNaN(projectId)) {
        url += '&project_id=' + parseInt(projectId);
    }
    // An analytics caller may pass the X-Request-ID of the request it is
    // reporting on (for example a failed feedback submit) so the server can
    // log the two together. The id is opaque, never a person, and is checked
    // against the server's accepted shape before it is sent.
    var requestId = options && options.requestId;
    if (requestId && /^[A-Za-z0-9-]{1,64}$/.test(requestId)) {
        url += '&request_id=' + encodeURIComponent(requestId);
    }
    url += '&event_key=' + newEventKey();
    sendEvent(url, 0);
}

// A write the server could not store (503), or a request that got no answer,
// is sent again with the same event_key, which the server stores only once.
// Each event is retried at most twice, and at most MAX_RETRYING wait at a time.
var RETRY_DELAYS_MS = [1000, 4000];
// A 429 means we are the load the limiter is absorbing. The event_key still
// makes one retry idempotent, so a single retry is safe, but it waits longer
// and is never repeated in a burst: at most one 429 retry per event, capped at
// 15s even if the server asks for more.
var RATE_LIMIT_RETRY_DELAY_MS = 5000;
var RATE_LIMIT_RETRY_MAX_DELAY_MS = 15000;
var MAX_RETRYING = 20;
var retrying = 0;

function sendEvent(url, attempt) {
    // keepalive lets the request outlive a click that navigates away (the
    // GitHub sign-in link), so paired click events are not cancelled
    // independently by the browser and lost.
    fetch(url, { method: 'POST', credentials: 'same-origin', keepalive: true }).then(function(response) {
        if (!response) return;
        if (response.status === 503) {
            retryEvent(url, attempt);
        } else if (response.status === 429 && attempt === 0) {
            retryRateLimited(url, response);
        }
    }, function() {
        retryEvent(url, attempt);
    });
}

function retryEvent(url, attempt) {
    if (attempt >= RETRY_DELAYS_MS.length || retrying >= MAX_RETRYING) return;
    retrying++;
    setTimeout(function() {
        retrying--;
        sendEvent(url, attempt + 1);
    }, RETRY_DELAYS_MS[attempt]);
}

function retryRateLimited(url, response) {
    if (retrying >= MAX_RETRYING) return;
    var delay = RATE_LIMIT_RETRY_DELAY_MS;
    var header = null;
    try {
        header = response.headers && response.headers.get ? response.headers.get('Retry-After') : null;
    } catch (e) {
        header = null;
    }
    var seconds = parseInt(header, 10);
    if (!isNaN(seconds) && seconds > 0) {
        delay = Math.min(seconds * 1000, RATE_LIMIT_RETRY_MAX_DELAY_MS);
    }
    retrying++;
    setTimeout(function() {
        retrying--;
        sendEvent(url, 1);
    }, delay);
}

function newEventKey() {
    var c = window.crypto;
    if (c && c.randomUUID) return c.randomUUID();
    var key = '';
    for (var i = 0; i < 32; i++) key += Math.floor(Math.random() * 16).toString(16);
    return key;
}

function getProjectId() {
    var match = window.location.pathname.match(/^\/project\/(\d+)\/?$/);
    return match ? parseInt(match[1]) : null;
}

window.CritiqueAnalytics = {
    trackEvent: trackEvent,
    getProjectId: getProjectId,
    trackPageView: trackPageView
};
