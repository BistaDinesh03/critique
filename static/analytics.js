// Track page view
function trackPageView() {
    var page = window.location.pathname;
    var projectId = getProjectId();
    var eventName = 'page_view';
    if (page === '/discover') eventName = 'discover_view';
    if (projectId) eventName = 'project_view';
    trackEvent(eventName, projectId);
}

function trackEvent(eventName, projectId) {
    // Strict validation - never send invalid events. The allowlist is
    // generated from backend/app/routes_analytics.py VALID_EVENTS so the two
    // sides cannot drift; see static/analytics_events.js.
    var VALID_EVENTS = window.CRITIQUE_VALID_ANALYTICS_EVENTS || [];
    if (!eventName || VALID_EVENTS.indexOf(eventName) === -1) {
        return; // Silently skip invalid events
    }
    var url = '/api/analytics/track?event_name=' + encodeURIComponent(eventName);
    if (projectId && !isNaN(projectId)) {
        url += '&project_id=' + parseInt(projectId);
    }
    url += '&event_key=' + newEventKey();
    sendEvent(url, 0);
}

// A write the server could not store (503), or a request that got no answer,
// is sent again with the same event_key, which the server stores only once.
// Each event is retried at most twice, and at most MAX_RETRYING wait at a time.
var RETRY_DELAYS_MS = [1000, 4000];
var MAX_RETRYING = 20;
var retrying = 0;

function sendEvent(url, attempt) {
    // keepalive lets the request outlive a click that navigates away (the
    // GitHub sign-in link), so paired click events are not cancelled
    // independently by the browser and lost.
    fetch(url, { method: 'POST', credentials: 'same-origin', keepalive: true }).then(function(response) {
        if (response && response.status === 503) retryEvent(url, attempt);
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
