// Critique UI Utilities
// Shared toast and modal system

var CritiqueUI = (function() {
    'use strict';

    function readReducedMotion() {
        try {
            if (typeof window !== 'undefined' && window.matchMedia) {
                var mq = window.matchMedia('(prefers-reduced-motion: reduce)');
                if (mq && typeof mq.matches === 'boolean') return mq.matches;
            }
        } catch (e) {
            // Treat an unusable media query as "motion allowed".
        }
        return false;
    }

    function scrollBehavior() {
        return readReducedMotion() ? 'auto' : 'smooth';
    }

    // ============ TOAST SYSTEM ============
    function showToast(message, type) {
        type = type || 'success';
        var container = document.getElementById('toast-container');
        if (!container) {
            container = document.createElement('div');
            container.id = 'toast-container';
            // Each toast owns its live-region semantics; keep the wrapper neutral.
            document.body.appendChild(container);
        }

        var toast = document.createElement('div');
        toast.className = 'toast toast-' + type;
        toast.setAttribute('role', type === 'error' ? 'alert' : 'status');

        var icon = document.createElement('span');
        icon.className = 'toast-icon';
        icon.setAttribute('aria-hidden', 'true');
        icon.textContent = type === 'success' ? '✓' : type === 'error' ? '✕' : 'ℹ';

        var text = document.createElement('span');
        text.className = 'toast-text';
        text.textContent = message;

        var dismissBtn = document.createElement('button');
        dismissBtn.type = 'button';
        dismissBtn.className = 'toast-dismiss';
        dismissBtn.setAttribute('aria-label', 'Dismiss notification');
        dismissBtn.textContent = '×';

        toast.appendChild(icon);
        toast.appendChild(text);
        toast.appendChild(dismissBtn);

        container.appendChild(toast);

        var dismissTimeout = null;
        var isPaused = false;

        function dismissToast() {
            toast.classList.add('toast-hide');
            setTimeout(function() {
                if (toast.parentNode) toast.parentNode.removeChild(toast);
            }, 200);
        }

        function startTimer() {
            if (dismissTimeout) clearTimeout(dismissTimeout);
            dismissTimeout = setTimeout(function() {
                if (!isPaused) dismissToast();
            }, 3500);
        }

        function pauseTimer() {
            isPaused = true;
            if (dismissTimeout) {
                clearTimeout(dismissTimeout);
                dismissTimeout = null;
            }
        }

        function resumeTimer() {
            isPaused = false;
            startTimer();
        }

        toast.addEventListener('mouseenter', pauseTimer);
        toast.addEventListener('mouseleave', resumeTimer);
        toast.addEventListener('focusin', pauseTimer);
        toast.addEventListener('focusout', resumeTimer);

        dismissBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            dismissToast();
        });

        // Click to dismiss
        toast.addEventListener('click', dismissToast);

        startTimer();
    }

    // ============ SESSION EXPIRED (403 on a form post) ============
    // A stale CSRF/session pair is fixed by reloading the page, and the pages
    // restore a saved draft on load. The flag lives for exactly one load, so a
    // second 403 straight after a "Refresh and retry" gets a stable message
    // instead of offering the same reload again.
    var SESSION_RETRY_KEY = 'critique_session_retry';
    var reloadedForSession = false;
    try {
        reloadedForSession = sessionStorage.getItem(SESSION_RETRY_KEY) === '1';
        sessionStorage.removeItem(SESSION_RETRY_KEY);
    } catch (e) {}

    // `saved` says what is kept ("Your answers are saved."); `saveDraft` keeps
    // it again on click, so answers changed after the error survive the reload.
    function showSessionExpired(msg, saved, saveDraft) {
        msg.className = 'alert alert-error';
        msg.setAttribute('role', 'alert');
        if (reloadedForSession) {
            msg.textContent = 'Your session still could not be confirmed. ' + saved +
                ' Sign out and back in, then try again.';
            return;
        }
        msg.textContent = 'Session expired. ' + saved + ' ';
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-secondary btn-sm';
        btn.textContent = 'Refresh and retry';
        btn.addEventListener('click', function() {
            if (saveDraft) saveDraft();
            try { sessionStorage.setItem(SESSION_RETRY_KEY, '1'); } catch (e) {}
            window.location.reload();
        });
        msg.appendChild(btn);
    }

    // ============ MODAL SYSTEM ============
    var confirmModalSequence = 0;

    function showConfirmModal(options) {
        var title = options.title || 'Confirm';
        var message = options.message || '';
        var confirmText = options.confirmText || 'Confirm';
        var cancelText = options.cancelText || 'Cancel';
        var destructive = options.destructive !== false;
        var onConfirm = options.onConfirm || function() {};
        var modalId = 'confirm-modal-' + (++confirmModalSequence);

        // Create backdrop
        var backdrop = document.createElement('div');
        backdrop.className = 'modal-backdrop';
        backdrop.setAttribute('data-modal-backdrop', '');

        // Create modal
        var modal = document.createElement('div');
        modal.className = 'modal';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-labelledby', modalId + '-title');
        modal.setAttribute('aria-describedby', modalId + '-description');

        var titleEl = document.createElement('h3');
        titleEl.id = modalId + '-title';
        titleEl.className = 'modal-title';
        titleEl.textContent = title;

        var bodyEl = document.createElement('div');
        bodyEl.id = modalId + '-description';
        bodyEl.className = 'modal-body';
        bodyEl.textContent = message;

        var actionsEl = document.createElement('div');
        actionsEl.className = 'modal-actions';

        var cancelBtn = document.createElement('button');
        cancelBtn.className = 'btn btn-secondary';
        cancelBtn.textContent = cancelText;
        cancelBtn.setAttribute('type', 'button');

        var confirmBtn = document.createElement('button');
        confirmBtn.className = destructive ? 'btn btn-danger' : 'btn btn-primary';
        confirmBtn.textContent = confirmText;
        confirmBtn.setAttribute('type', 'button');

        actionsEl.appendChild(cancelBtn);
        actionsEl.appendChild(confirmBtn);

        modal.appendChild(titleEl);
        modal.appendChild(bodyEl);
        modal.appendChild(actionsEl);

        backdrop.appendChild(modal);
        var previousActiveElement = document.activeElement;
        document.body.appendChild(backdrop);

        // Prevent body scroll
        document.body.style.overflow = 'hidden';

        function keyHandler(e) {
            if (e.key === 'Escape') {
                closeModal();
                return;
            }
            if (e.key === 'Tab') {
                var focusable = modal.querySelectorAll('button:not([disabled]), [tabindex]:not([tabindex="-1"])');
                if (!focusable || focusable.length === 0) return;
                var first = focusable[0];
                var last = focusable[focusable.length - 1];
                if (e.shiftKey) {
                    if (document.activeElement === first) {
                        e.preventDefault();
                        last.focus();
                    }
                } else {
                    if (document.activeElement === last) {
                        e.preventDefault();
                        first.focus();
                    }
                }
            }
        }

        function closeModal() {
            document.removeEventListener('keydown', keyHandler);
            document.body.style.overflow = '';
            if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
            if (previousActiveElement && typeof previousActiveElement.focus === 'function') {
                previousActiveElement.focus();
            }
        }

        function handleConfirm() {
            confirmBtn.disabled = true;
            confirmBtn.textContent = 'Working...';
            onConfirm(function() {
                closeModal();
            }, function() {
                confirmBtn.disabled = false;
                confirmBtn.textContent = confirmText;
            });
        }

        cancelBtn.addEventListener('click', closeModal);
        backdrop.addEventListener('click', function(e) {
            if (e.target === backdrop) closeModal();
        });
        confirmBtn.addEventListener('click', handleConfirm);
        document.addEventListener('keydown', keyHandler);

        // Focus confirm button
        setTimeout(function() { confirmBtn.focus(); }, 100);

        return {
            close: closeModal
        };
    }

    // ============ AUTH CHOICE (GitHub + email) ============
    // One shared "Continue with GitHub / Continue with email" prompt so every
    // login-required action offers both existing methods the same way.

    var GITHUB_ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 22v-4a4.8 4.8 0 0 0-1-3.5c3 0 6-2 6-5.5.08-1.25-.27-2.48-1-3.5.28-1.15.28-2.35 0-3.5 0 0-1 0-3 1.5-2.64-.5-5.36-.5-8 0C6 2 5 2 5 2c-.3 1.15-.3 2.35 0 3.5A5.403 5.403 0 0 0 4 9c0 3.5 3 5.5 6 5.5-.39.49-.68 1.05-.85 1.65-.17.6-.22 1.23-.15 1.85v4"/><path d="M9 18c-4.51 2-5-2-7-2"/></svg>';
    var EMAIL_ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-10 7L2 7"/></svg>';

    function trackAuthEvent(name, projectId) {
        if (window.CritiqueAnalytics && typeof window.CritiqueAnalytics.trackEvent === 'function') {
            window.CritiqueAnalytics.trackEvent(name, projectId);
        }
    }

    function readCsrfToken() {
        if (typeof window.getCsrfToken === 'function') {
            try {
                var fromPage = window.getCsrfToken();
                if (fromPage) return fromPage;
            } catch (e) {}
        }
        var match = document.cookie.match(/(?:^|;\s*)critique_csrf=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : '';
    }

    function authReturnTo(config) {
        return (config && config.returnTo) || window.location.pathname;
    }

    function appendText(el, className, text) {
        var node = document.createElement('p');
        node.className = className;
        node.textContent = text;
        el.appendChild(node);
        return node;
    }

    // Shared copy. Every login gate uses the same words for the same action so
    // the choice feels like one product rather than a per-page form.
    var AUTH_COPY = {
        welcomeTitle: 'Welcome to Critique',
        welcomeMessage: 'Get honest feedback on your projects from real people.',
        githubNote: 'GitHub takes one click if you already have an account. Email works just as well.',
        emailTitle: 'Continue with email',
        emailMessage: "We'll send you a secure sign-in link. No password needed.",
        send: 'Email me a sign-in link',
        sending: 'Sending sign-in link\u2026',
        checkTitle: 'Check your inbox',
        requestReceivedTitle: 'Request received',
        resend: 'Resend sign-in link',
        resending: 'Sending another link\u2026',
        changeEmail: 'Change email',
        genericError: "We couldn't send the link. Check your connection and try again.",
        rateLimitError: 'Too many attempts. Please wait about 15 minutes, then try again.'
    };

    var EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    var RESEND_COOLDOWN_MS = 60 * 1000;
    var emailFieldSeq = 0;

    function makeTitle(text) {
        var title = document.createElement('h2');
        title.className = 'login-prompt-title';
        title.textContent = text;
        title.setAttribute('tabindex', '-1');
        return title;
    }

    function focusAfterRender(node) {
        if (!node || typeof node.focus !== 'function') return;
        try {
            node.focus({ preventScroll: true });
        } catch (e) {
            try { node.focus(); } catch (e2) {}
        }
    }

    // Renders: title / message / GitHub button / email button / supporting notes.
    // config = {
    //   title, message, notes[], returnTo, context,
    //   onStart(method)  -> called when a method is chosen (save drafts here),
    //   emailSentHint, resendCooldownMs
    // }
    function renderAuthChoice(el, config, focusTarget) {
        if (!el) return;
        config = config || {};
        var context = config.context === undefined ? null : config.context;

        el.innerHTML = '';
        el.className = 'login-prompt';
        el.removeAttribute('aria-busy');

        var title = makeTitle(config.title || AUTH_COPY.welcomeTitle);
        el.appendChild(title);
        appendText(el, 'login-prompt-text', config.message || AUTH_COPY.welcomeMessage);

        var actions = document.createElement('div');
        actions.className = 'login-prompt-actions';

        var ghLink = document.createElement('a');
        ghLink.className = 'btn btn-primary';
        ghLink.href = '/auth/login?return_to=' + encodeURIComponent(authReturnTo(config));
        ghLink.innerHTML = GITHUB_ICON + '<span>Continue with GitHub</span>';
        ghLink.addEventListener('click', function() {
            trackAuthEvent('auth_method_selected_github', context);
            if (typeof config.onStart === 'function') config.onStart('github');
            trackAuthEvent('login_started', context);
            ghLink.setAttribute('aria-busy', 'true');
            ghLink.style.pointerEvents = 'none';
            ghLink.style.opacity = '0.7';
            var ghSpan = ghLink.querySelector('span');
            if (ghSpan) ghSpan.textContent = 'Connecting to GitHub\u2026';
        });
        actions.appendChild(ghLink);

        var emailBtn = document.createElement('button');
        emailBtn.type = 'button';
        emailBtn.className = 'btn btn-secondary';
        emailBtn.innerHTML = EMAIL_ICON + '<span>Continue with email</span>';
        emailBtn.addEventListener('click', function() {
            trackAuthEvent('auth_method_selected_email', context);
            if (typeof config.onStart === 'function') config.onStart('email');
            renderEmailForm(el, config);
        });
        actions.appendChild(emailBtn);

        el.appendChild(actions);

        var notes = config.notes && config.notes.length ? config.notes.slice() : ['No password required.'];
        if (notes.indexOf(AUTH_COPY.githubNote) === -1) notes.push(AUTH_COPY.githubNote);
        for (var i = 0; i < notes.length; i++) {
            appendText(el, 'login-prompt-note', notes[i]);
        }

        // Focus management: the gate is a new screen, so keyboard users start
        // at its heading. Going Back from the email form targets the email
        // option they came from instead.
        if (focusTarget === 'email') focusAfterRender(emailBtn);
        else focusAfterRender(title);
    }

    function renderEmailForm(el, config, initialEmail) {
        config = config || {};
        var context = config.context === undefined ? null : config.context;

        el.innerHTML = '';
        el.className = 'login-prompt';
        el.removeAttribute('aria-busy');

        el.appendChild(makeTitle(AUTH_COPY.emailTitle));
        appendText(el, 'login-prompt-text', AUTH_COPY.emailMessage);

        var form = document.createElement('form');
        form.className = 'login-prompt-form';
        form.setAttribute('novalidate', 'novalidate');

        var fieldId = 'auth-email-' + (++emailFieldSeq);
        var errorId = fieldId + '-error';

        var field = document.createElement('div');
        field.className = 'login-prompt-field';

        var label = document.createElement('label');
        label.className = 'login-prompt-field-label';
        label.setAttribute('for', fieldId);
        label.textContent = 'Email';
        field.appendChild(label);

        var emailInput = document.createElement('input');
        emailInput.type = 'email';
        emailInput.id = fieldId;
        emailInput.name = 'email';
        emailInput.required = true;
        emailInput.autocomplete = 'email';
        emailInput.placeholder = 'you@example.com';
        emailInput.value = initialEmail || '';
        emailInput.setAttribute('autocomplete', 'email');
        emailInput.setAttribute('inputmode', 'email');
        emailInput.setAttribute('autocapitalize', 'none');
        emailInput.setAttribute('spellcheck', 'false');
        emailInput.setAttribute('aria-describedby', errorId);
        emailInput.setAttribute('aria-invalid', 'false');
        emailInput.className = 'form-input';
        field.appendChild(emailInput);

        var errorEl = document.createElement('p');
        errorEl.className = 'login-prompt-error';
        errorEl.id = errorId;
        errorEl.setAttribute('role', 'alert');
        field.appendChild(errorEl);

        form.appendChild(field);

        var sendBtn = document.createElement('button');
        sendBtn.type = 'submit';
        sendBtn.className = 'btn btn-primary';
        sendBtn.textContent = AUTH_COPY.send;
        form.appendChild(sendBtn);

        var backBtn = document.createElement('button');
        backBtn.type = 'button';
        backBtn.className = 'btn-link';
        backBtn.textContent = 'Back';
        backBtn.setAttribute('aria-label', 'Back to sign-in options');
        backBtn.addEventListener('click', function() {
            if (submitting) return;
            renderAuthChoice(el, config, 'email');
        });
        form.appendChild(backBtn);

        var submitting = false;

        function setBusy(busy) {
            submitting = busy;
            sendBtn.disabled = busy;
            backBtn.disabled = busy;
            sendBtn.setAttribute('aria-busy', busy ? 'true' : 'false');
            sendBtn.textContent = busy ? AUTH_COPY.sending : AUTH_COPY.send;
        }

        function showError(message) {
            errorEl.textContent = message;
            emailInput.setAttribute('aria-invalid', 'true');
        }

        emailInput.addEventListener('input', function() {
            if (!errorEl.textContent) return;
            errorEl.textContent = '';
            emailInput.setAttribute('aria-invalid', 'false');
        });

        form.addEventListener('submit', async function(e) {
            e.preventDefault();
            e.stopPropagation();
            // A second submit while the first request is in flight must not
            // send a second link.
            if (submitting) return;
            errorEl.textContent = '';
            emailInput.setAttribute('aria-invalid', 'false');

            var emailValue = (emailInput.value || '').trim();
            if (!EMAIL_PATTERN.test(emailValue)) {
                showError('Enter a valid email address, like you@example.com.');
                focusAfterRender(emailInput);
                return;
            }

            setBusy(true);

            try {
                var response = await fetch('/auth/email/start', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': readCsrfToken()
                    },
                    credentials: 'same-origin',
                    body: JSON.stringify({
                        email: emailValue,
                        return_to: authReturnTo(config)
                    })
                });
                if (response.ok) {
                    var data = null;
                    try {
                        data = await response.json();
                    } catch (e) {
                        data = null;
                    }
                    if (data && data.sent === true) {
                        trackAuthEvent('email_verification_sent', context);
                        // Count the attempt on the same rule as GitHub: GitHub
                        // fires login_started when the visitor is handed to the
                        // provider, so email fires it when the provider confirms
                        // the sign-in link was accepted. Failed sends emit neither.
                        trackAuthEvent('login_started', context);
                    }
                    // The endpoint answers generically, so this never reveals
                    // whether an account exists. When `sent` is false (cooldown
                    // or dispatch failure), avoid claiming an email went out.
                    renderCheckEmail(el, config, emailValue, !!(data && data.sent === true));
                    return;
                }
                setBusy(false);
                showError(response.status === 429
                    ? AUTH_COPY.rateLimitError
                    : AUTH_COPY.genericError);
            } catch (err) {
                setBusy(false);
                showError(AUTH_COPY.genericError);
            }
        });

        el.appendChild(form);
        focusAfterRender(emailInput);
    }

    function renderCheckEmail(el, config, emailValue, delivered) {
        config = config || {};
        var context = config.context === undefined ? null : config.context;
        var cooldownMs = typeof config.resendCooldownMs === 'number'
            ? config.resendCooldownMs
            : RESEND_COOLDOWN_MS;

        el.innerHTML = '';
        el.className = 'login-prompt';
        el.removeAttribute('aria-busy');

        var title = makeTitle(delivered ? AUTH_COPY.checkTitle : AUTH_COPY.requestReceivedTitle);
        el.appendChild(title);

        var sent = document.createElement('p');
        sent.className = 'login-prompt-text';
        if (delivered) {
            sent.appendChild(document.createTextNode('We sent a secure sign-in link to '));
        } else {
            sent.appendChild(document.createTextNode('We received a sign-in request for '));
        }
        var address = document.createElement('strong');
        address.className = 'login-prompt-email';
        address.textContent = emailValue;
        sent.appendChild(address);
        sent.appendChild(document.createTextNode('.'));
        el.appendChild(sent);

        if (delivered) {
            appendText(
                el,
                'login-prompt-note',
                config.emailSentHint || 'Click the link in the email to finish signing in.'
            );
            appendText(
                el,
                'login-prompt-note',
                'The link expires in 24 hours and can only be used once.'
            );
            appendText(
                el,
                'login-prompt-note',
                "Don't see it? Check your spam or promotions folder."
            );
        } else {
            appendText(
                el,
                'login-prompt-note',
                'If a link was already requested, it may still be on its way. Wait a minute before requesting another.'
            );
        }

        var status = document.createElement('p');
        status.className = 'login-prompt-status';
        status.setAttribute('role', 'status');
        status.setAttribute('aria-live', 'polite');
        el.appendChild(status);

        var resendBtn = document.createElement('button');
        resendBtn.type = 'button';
        resendBtn.className = 'btn btn-secondary';
        resendBtn.textContent = AUTH_COPY.resend;
        el.appendChild(resendBtn);

        var changeBtn = document.createElement('button');
        changeBtn.type = 'button';
        changeBtn.className = 'btn-link';
        changeBtn.textContent = AUTH_COPY.changeEmail;
        el.appendChild(changeBtn);

        if (cooldownMs <= 0) {
            resendBtn.disabled = false;
        }

        var lastSentAt = Date.now();
        var resending = false;
        var timer = null;

        function secondsLeft() {
            var elapsed = Date.now() - lastSentAt;
            var left = cooldownMs - elapsed;
            return left > 0 ? Math.ceil(left / 1000) : 0;
        }

        function paintCooldown() {
            var left = secondsLeft();
            if (left > 0) {
                resendBtn.disabled = true;
                resendBtn.textContent = 'Resend in ' + left + 's';
            } else {
                resendBtn.disabled = false;
                resendBtn.textContent = AUTH_COPY.resend;
            }
        }

        paintCooldown();
        if (cooldownMs > 0 && typeof setInterval === 'function') {
            timer = setInterval(function() {
                paintCooldown();
                if (secondsLeft() === 0 && timer !== null) {
                    clearInterval(timer);
                    timer = null;
                }
            }, 1000);
        }

        resendBtn.addEventListener('click', async function() {
            if (resending) return;
            var left = secondsLeft();
            if (left > 0) {
                status.textContent = 'You can request another link in ' + left + ' seconds.';
                return;
            }

            resending = true;
            status.textContent = '';
            resendBtn.disabled = true;
            resendBtn.setAttribute('aria-busy', 'true');
            resendBtn.textContent = AUTH_COPY.resending;

            try {
                var response = await fetch('/auth/email/start', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': readCsrfToken()
                    },
                    credentials: 'same-origin',
                    body: JSON.stringify({
                        email: emailValue,
                        return_to: authReturnTo(config)
                    })
                });
                if (response.ok) {
                    var resData = null;
                    try {
                        resData = await response.json();
                    } catch (e) {
                        resData = null;
                    }
                    if (resData && resData.sent === true) {
                        trackAuthEvent('email_verification_sent', context);
                        status.textContent = 'A new sign-in link is on its way. Check your inbox.';
                    } else {
                        status.textContent = 'Request received. If a link can be sent, it may already be on its way. Wait a minute before requesting another.';
                    }
                    lastSentAt = Date.now();
                    paintCooldown();
                } else if (response.status === 429) {
                    status.textContent = AUTH_COPY.rateLimitError;
                    resendBtn.disabled = false;
                    resendBtn.textContent = AUTH_COPY.resend;
                } else {
                    status.textContent = AUTH_COPY.genericError;
                    resendBtn.disabled = false;
                    resendBtn.textContent = AUTH_COPY.resend;
                }
            } catch (err) {
                status.textContent = AUTH_COPY.genericError;
                resendBtn.disabled = false;
                resendBtn.textContent = AUTH_COPY.resend;
            }

            resending = false;
            resendBtn.setAttribute('aria-busy', 'false');
        });

        changeBtn.addEventListener('click', function() {
            if (resending) return;
            if (timer !== null) {
                clearInterval(timer);
                timer = null;
            }
            renderEmailForm(el, config, emailValue);
        });

        focusAfterRender(title);
    }

    // Adds an auth-choice menu to the navbar Login button. The button keeps its
    // href, so with JavaScript unavailable it still starts a GitHub login.
    var navLoginPromptShown = false;

    function initNavLogin() {
        var btn = document.getElementById('login-btn');
        var nav = document.getElementById('navbar-nav');
        if (!btn || !nav || !btn.parentNode || btn.dataset.authMenuInit === 'true') return;
        btn.dataset.authMenuInit = 'true';

        btn.setAttribute('aria-haspopup', 'true');
        btn.setAttribute('aria-expanded', 'false');
        btn.setAttribute('aria-controls', 'nav-login-menu');
        // The markup still labels this control "Login with GitHub", which was
        // true while the link went straight to GitHub. It now opens a choice of
        // both methods, so the accessible name follows the visible "Login" text.
        btn.setAttribute('aria-label', 'Login');

        var menu = document.createElement('div');
        menu.className = 'nav-login-menu';
        menu.id = 'nav-login-menu';
        menu.hidden = true;

        var panel = document.createElement('div');
        menu.appendChild(panel);
        btn.parentNode.insertBefore(menu, btn.nextSibling);

        function closeMenu() {
            if (menu.hidden) return;
            menu.hidden = true;
            btn.setAttribute('aria-expanded', 'false');
        }

        function openMenu() {
            menu.hidden = false;
            btn.setAttribute('aria-expanded', 'true');
            if (!navLoginPromptShown) {
                navLoginPromptShown = true;
                trackAuthEvent('login_prompt_shown', null);
            }
            renderAuthChoice(panel, {
                returnTo: window.location.pathname + window.location.search,
                emailSentHint: 'Click the link in the email to finish signing in.'
            });
        }

        btn.addEventListener('click', function(e) {
            e.preventDefault();
            // This control discloses a menu; it is not a navigation link. Every
            // page closes the mobile nav when an <a> inside it is clicked, and
            // on <=768px that nav is display:none unless .navbar-nav-open, so
            // letting the click bubble collapsed the panel containing this menu
            // the instant it opened (reproducible only when the tap landed on
            // the label rather than its inline SVG icon).
            e.stopPropagation();
            if (menu.hidden) openMenu();
            else closeMenu();
        });

        document.addEventListener('click', function(e) {
            if (menu.hidden) return;
            // Decide from the dispatch-time event path: choosing an option
            // re-renders the panel, which can detach e.target before this
            // listener runs and would otherwise close the menu we just used.
            var inside;
            if (typeof e.composedPath === 'function') {
                var path = e.composedPath();
                inside = path.indexOf(menu) !== -1 || path.indexOf(btn) !== -1;
            } else {
                inside = !e.target ||
                    menu.contains(e.target) ||
                    btn.contains(e.target);
            }
            if (!inside) closeMenu();
        });

        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape' && !menu.hidden) {
                closeMenu();
                btn.focus();
            }
        });
    }

    // ============ MY PROJECTS NAV UNREAD BADGE ============
    // Aggregate unread feedback across the maker's projects. Reuses the
    // existing /api/projects/my/list payload (each item already carries
    // unread_count), so there is no parallel notification state or endpoint.
    var navUnreadCount = null;
    var navUnreadRequest = null;
    var navUnreadRequestSeq = 0;
    var navUnreadLatestSeq = 0;

    function navUnreadIsEnabled() {
        var root = document.documentElement;
        return !!(root && typeof root.getAttribute === 'function' &&
            root.getAttribute('data-auth') === 'in');
    }

    function normalizeNavUnreadCount(value) {
        var count = Number(value);
        if (!isFinite(count) || count <= 0) return 0;
        return Math.floor(count);
    }

    function renderNavUnread() {
        var link = document.getElementById('nav-my-projects');
        if (!link) return;
        var badge = link.querySelector ? link.querySelector('.nav-unread-badge') : null;
        var count = navUnreadCount;
        if (count === null || count <= 0) {
            if (badge && badge.parentNode) badge.parentNode.removeChild(badge);
            if (link.removeAttribute) link.removeAttribute('aria-label');
            return;
        }
        if (!badge) {
            badge = document.createElement('span');
            badge.id = 'nav-unread-badge';
            badge.className = 'nav-unread-badge';
            badge.setAttribute('aria-hidden', 'true');
            link.appendChild(badge);
        }
        badge.textContent = count > 99 ? '99+' : String(count);
        // The badge is visual only; the link's accessible name carries the
        // full count so assistive tech reads "My Projects, 3 unread responses".
        link.setAttribute(
            'aria-label',
            'My Projects, ' + count + ' unread response' + (count === 1 ? '' : 's')
        );
    }

    function setNavUnreadCount(value) {
        navUnreadCount = normalizeNavUnreadCount(value);
        renderNavUnread();
        return navUnreadCount;
    }

    function refreshNavUnread(force) {
        if (navUnreadRequest && !force) return navUnreadRequest;
        var seq = ++navUnreadRequestSeq;
        navUnreadLatestSeq = seq;
        if (typeof fetch !== 'function') {
            navUnreadRequest = null;
            navUnreadCount = null;
            renderNavUnread();
            return Promise.resolve(0);
        }
        var request = fetch('/api/projects/my/list', { credentials: 'same-origin' })
            .then(function(response) {
                if (!response.ok) return null;
                return response.json();
            })
            .then(function(projects) {
                // A forced refresh supersedes an earlier in-flight read; never
                // let the older response overwrite the newer aggregate.
                if (seq !== navUnreadLatestSeq) return 0;
                if (!Array.isArray(projects)) {
                    navUnreadCount = null;
                    renderNavUnread();
                    return 0;
                }
                var total = 0;
                for (var i = 0; i < projects.length; i++) {
                    var item = projects[i] || {};
                    var count = Number(item.unread_count);
                    if (isFinite(count) && count > 0) total += Math.floor(count);
                }
                setNavUnreadCount(total);
                return total;
            })
            .catch(function() {
                if (seq !== navUnreadLatestSeq) return 0;
                navUnreadCount = null;
                renderNavUnread();
                return 0;
            })
            .then(function(total) {
                if (navUnreadRequest === request) navUnreadRequest = null;
                return total;
            });
        navUnreadRequest = request;
        return request;
    }

    function initNavUnread() {
        var path = (window.location && window.location.pathname) || '';
        // My Projects feeds the aggregate from the list response it already
        // loads. The results page refreshes after its mark-read attempt settles
        // so its one list request sees the committed read state and cannot race
        // the mutation. Neither page should fetch the list a second time.
        if (path === '/my-projects' || /^\/project\/[^/]+\/results\/?$/.test(path)) return;
        if (!navUnreadIsEnabled()) return;
        refreshNavUnread();
    }

    // ============ THEME TOGGLE ============
    var THEME_STORAGE_KEY = 'critique-theme';

    function getStoredTheme() {
        try {
            var saved = localStorage.getItem(THEME_STORAGE_KEY);
            return (saved === 'dark' || saved === 'light') ? saved : null;
        } catch (e) {
            return null;
        }
    }

    function getSystemPrefersDark() {
        try {
            if (typeof window !== 'undefined' && window.matchMedia) {
                var mq = window.matchMedia('(prefers-color-scheme: dark)');
                return !!(mq && mq.matches);
            }
        } catch (e) {}
        return false;
    }

    function getEffectiveTheme() {
        var attr = document.documentElement && document.documentElement.getAttribute
            ? document.documentElement.getAttribute('data-theme')
            : null;
        if (attr === 'dark' || attr === 'light') return attr;
        var stored = getStoredTheme();
        if (stored) return stored;
        return getSystemPrefersDark() ? 'dark' : 'light';
    }

    function syncThemeButton(btn) {
        if (!btn) return;
        var isDark = getEffectiveTheme() === 'dark';
        btn.setAttribute('aria-pressed', isDark ? 'true' : 'false');
        btn.setAttribute('aria-label', isDark ? 'Switch to light theme' : 'Switch to dark theme');
        btn.setAttribute('title', isDark ? 'Switch to light theme' : 'Switch to dark theme');
    }

    function applyTheme(theme) {
        if (theme !== 'dark' && theme !== 'light') return;
        if (document.documentElement && document.documentElement.setAttribute) {
            document.documentElement.setAttribute('data-theme', theme);
        }
        try {
            localStorage.setItem(THEME_STORAGE_KEY, theme);
        } catch (e) {}
        syncThemeButton(document.getElementById('theme-toggle'));
    }

    function toggleTheme() {
        var next = getEffectiveTheme() === 'dark' ? 'light' : 'dark';
        applyTheme(next);
        return next;
    }

    function initThemeToggle() {
        var stored = getStoredTheme();
        if (stored && document.documentElement && document.documentElement.setAttribute) {
            document.documentElement.setAttribute('data-theme', stored);
        }
        var btn = document.getElementById('theme-toggle');
        if (!btn || btn.dataset.themeInit === 'true') return;
        btn.dataset.themeInit = 'true';
        syncThemeButton(btn);
        btn.addEventListener('click', function() {
            toggleTheme();
        });
        try {
            if (typeof window !== 'undefined' && window.matchMedia) {
                var mq = window.matchMedia('(prefers-color-scheme: dark)');
                var onChange = function() {
                    if (!getStoredTheme()) {
                        syncThemeButton(btn);
                    }
                };
                if (mq && mq.addEventListener) mq.addEventListener('change', onChange);
                else if (mq && mq.addListener) mq.addListener(onChange);
            }
        } catch (e) {}
    }

    function initFooterYear() {
        if (!document.querySelectorAll) return;
        var nodes = document.querySelectorAll('.footer-year');
        if (!nodes || !nodes.length) return;
        var year = String(new Date().getFullYear());
        for (var i = 0; i < nodes.length; i++) {
            nodes[i].textContent = year;
        }
    }

    // ============ LOGOUT ============
    // The Logout anchors point at a safe GET explanation page so they never
    // look like a successful logout without JavaScript. With JavaScript, an
    // ordinary left click is intercepted here for every page and sent as a
    // CSRF-protected POST. Cookies are cleared by the server response only.
    var logoutInFlight = false;
    var logoutClickBound = false;

    function findLogoutAnchor(event) {
        var path = typeof event.composedPath === 'function' ? event.composedPath() : null;
        if (!path || !path.length) {
            path = [];
            var node = event.target;
            var seen = [];
            while (node && seen.indexOf(node) === -1) {
                path.push(node);
                seen.push(node);
                node = node.parentNode;
            }
        }
        for (var i = 0; i < path.length; i++) {
            var candidate = path[i];
            if (!candidate || !candidate.tagName) continue;
            if (String(candidate.tagName).toLowerCase() !== 'a') continue;
            if (candidate.id === 'logout-btn') return candidate;
            var href = candidate.getAttribute ? candidate.getAttribute('href') : null;
            if (href === '/auth/logout-confirm' || href === '/auth/logout') return candidate;
        }
        return null;
    }

    function handleLogoutClick(event) {
        if (!event || event.defaultPrevented) return;
        var anchor = findLogoutAnchor(event);
        if (!anchor) return;
        // Modified and non-left clicks keep the browser's normal link behavior.
        if ((typeof event.button === 'number' && event.button !== 0) ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
            return;
        }
        event.preventDefault();
        if (logoutInFlight) return;
        logoutInFlight = true;

        fetch('/auth/logout', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'X-CSRF-Token': readCsrfToken() }
        }).then(function(response) {
            if (response && (response.ok || response.status === 303)) {
                if (window.location && typeof window.location.assign === 'function') {
                    window.location.assign('/');
                } else {
                    window.location.href = '/';
                }
                return;
            }
            throw new Error('logout failed');
        }).catch(function() {
            logoutInFlight = false;
            var message = 'Unable to log out. Please try again.';
            // Use the shared UI export when present so toast capture and page
            // overrides see the error just like other shared notifications.
            if (typeof window !== 'undefined' && window.CritiqueUI &&
                typeof window.CritiqueUI.showToast === 'function') {
                window.CritiqueUI.showToast(message, 'error');
            } else {
                showToast(message, 'error');
            }
        });
    }

    function initLogout() {
        if (logoutClickBound) return;
        logoutClickBound = true;
        document.addEventListener('click', handleLogoutClick);
    }

    function initSharedUI() {
        initLogout();
        initNavLogin();
        initNavUnread();
        initThemeToggle();
        initBackToTop();
        initFooterYear();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initSharedUI);
    } else {
        initSharedUI();
    }

    // ============ BACK-TO-TOP BUTTON ============
    var SHOW_AFTER = 300;

    function initBackToTop() {
        var btn = document.getElementById('back-to-top');
        if (!btn) return;

        function update() {
            btn.hidden = window.scrollY <= SHOW_AFTER;
        }

        window.addEventListener('scroll', update, { passive: true });
        update();

        btn.addEventListener('click', function() {
            window.scrollTo({
                top: 0,
                behavior: scrollBehavior()
            });
        });
    }

    // ============ DATE / AGE FORMATTING ============
    // Real age from a UTC/ISO timestamp: localized via Intl when available,
    // falling back to classic English strings when Intl is unavailable.
    function formatAge(value, locale) {
        if (!value) return '';
        var iso = String(value);
        if (!/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso)) {
            iso += /[Tt]/.test(iso) ? 'Z' : 'T00:00:00Z';
        }
        var then = new Date(iso);
        if (isNaN(then.getTime())) return '';
        var diff = Date.now() - then.getTime();
        if (diff < 0) diff = 0;

        var resolvedLocale = locale ||
            (typeof document !== 'undefined' && document.documentElement && document.documentElement.lang) ||
            (typeof navigator !== 'undefined' && navigator.language) ||
            undefined;

        var hasRtf = typeof Intl !== 'undefined' && typeof Intl.RelativeTimeFormat === 'function';
        var hasDtf = typeof Intl !== 'undefined' && typeof Intl.DateTimeFormat === 'function';

        var minutes = Math.floor(diff / 60000);
        if (minutes < 1) {
            if (hasRtf) {
                try {
                    var rtfAuto = new Intl.RelativeTimeFormat(resolvedLocale, { numeric: 'auto' });
                    var effectiveLocale = (rtfAuto.resolvedOptions && rtfAuto.resolvedOptions().locale) || resolvedLocale || '';
                    if (String(effectiveLocale).toLowerCase().indexOf('en') === 0) {
                        return 'Just now';
                    }
                    return rtfAuto.format(0, 'second');
                } catch (e) {}
            }
            return 'Just now';
        }
        if (minutes < 60) {
            if (hasRtf) {
                try {
                    return new Intl.RelativeTimeFormat(resolvedLocale, { numeric: 'always', style: 'short' }).format(-minutes, 'minute');
                } catch (e) {}
            }
            return minutes + 'm ago';
        }
        var hours = Math.floor(minutes / 60);
        if (hours < 24) {
            if (hasRtf) {
                try {
                    return new Intl.RelativeTimeFormat(resolvedLocale, { numeric: 'always', style: 'short' }).format(-hours, 'hour');
                } catch (e) {}
            }
            return hours + 'h ago';
        }
        var days = Math.floor(hours / 24);
        if (days === 1) {
            if (hasRtf) {
                try {
                    var dayLabel = new Intl.RelativeTimeFormat(resolvedLocale, { numeric: 'auto' }).format(-1, 'day');
                    return dayLabel ? dayLabel.charAt(0).toUpperCase() + dayLabel.slice(1) : 'Yesterday';
                } catch (e) {}
            }
            return 'Yesterday';
        }
        if (days < 7) {
            if (hasRtf) {
                try {
                    return new Intl.RelativeTimeFormat(resolvedLocale, { numeric: 'always', style: 'long' }).format(-days, 'day');
                } catch (e) {}
            }
            return days + ' days ago';
        }
        var sameYear = then.getUTCFullYear() === new Date().getUTCFullYear();
        if (hasDtf) {
            try {
                var opts = sameYear
                    ? { month: 'short', day: 'numeric', timeZone: 'UTC' }
                    : { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' };
                return new Intl.DateTimeFormat(resolvedLocale, opts).format(then);
            } catch (e) {}
        }
        var months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
        var label = months[then.getUTCMonth()] + ' ' + then.getUTCDate();
        if (!sameYear) {
            label += ', ' + then.getUTCFullYear();
        }
        return label;
    }

    // ============ GLOBAL ERROR HANDLER ============
    // Logs unhandled errors and shows one non-blocking notice. Never calls
    // preventDefault (DevTools still reports) and never shows error details.
    function showGlobalErrorNotice() {
        if (document.getElementById('global-error-notice') || !document.body) return;
        var box = document.createElement('div');
        box.id = 'global-error-notice';
        box.setAttribute('data-global-error', '');
        box.setAttribute('role', 'alert');
        box.setAttribute('aria-live', 'assertive');
        box.style.cssText = 'position:fixed;left:50%;bottom:16px;transform:translateX(-50%);' +
            'z-index:10000;max-width:92vw;display:flex;gap:12px;align-items:center;flex-wrap:wrap;' +
            'padding:12px 16px;border-radius:8px;background:#1f2937;color:#fff;' +
            'box-shadow:0 4px 16px rgba(0,0,0,.3);font:14px/1.4 system-ui,sans-serif;';

        var msg = document.createElement('span');
        msg.textContent = 'Something went wrong on this page. Reloading may fix it.';
        box.appendChild(msg);

        [['reload', 'Reload', function() { window.location.reload(); }],
         ['dismiss', 'Dismiss', function() { box.remove(); }]].forEach(function(a) {
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.setAttribute('data-error-action', a[0]);
            btn.textContent = a[1];
            btn.style.cssText = 'cursor:pointer;padding:6px 12px;border-radius:6px;border:1px solid #fff;' +
                'background:' + (a[0] === 'reload' ? '#fff' : 'transparent') + ';' +
                'color:' + (a[0] === 'reload' ? '#1f2937' : '#fff') + ';font:inherit;';
            btn.addEventListener('click', a[2]);
            box.appendChild(btn);
        });
        document.body.appendChild(box);
    }

    function isBenignError(message, err) {
        if (err && err.name === 'AbortError') return true;
        return /ResizeObserver loop/.test(String(message || ''));
    }

    function fetchWithTimeout(url, options, timeoutMs) {
        var ms = (typeof timeoutMs === 'number' && timeoutMs > 0) ? timeoutMs : 10000;
        var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
        var timedOut = false;
        var onTimeout = null;
        var timer = controller ? setTimeout(function() {
            timedOut = true;
            controller.abort();
            if (onTimeout) onTimeout();
        }, ms) : null;

        function clearTimer() {
            if (timer) {
                clearTimeout(timer);
                timer = null;
            }
        }

        function makeTimeoutError(err) {
            if (err && typeof err === 'object') {
                err.isTimeout = true;
                return err;
            }
            var timeoutErr = new Error('Request timed out');
            timeoutErr.name = 'AbortError';
            timeoutErr.isTimeout = true;
            return timeoutErr;
        }

        function wrapBodyReader(res, method) {
            if (typeof res[method] !== 'function') return undefined;
            return function() {
                if (timedOut) {
                    clearTimer();
                    return Promise.reject(makeTimeoutError());
                }
                return new Promise(function(resolve, reject) {
                    onTimeout = function() {
                        reject(makeTimeoutError());
                    };
                    Promise.resolve(res[method]()).then(
                        function(val) {
                            clearTimer();
                            resolve(val);
                        },
                        function(err) {
                            clearTimer();
                            reject(timedOut ? makeTimeoutError(err) : err);
                        }
                    );
                });
            };
        }

        var fetchOpts = Object.assign({}, options || {});
        if (controller) fetchOpts.signal = controller.signal;
        return fetch(url, fetchOpts).then(
            function(res) {
                if (!res || !res.ok) {
                    clearTimer();
                    return res;
                }
                return {
                    ok: res.ok,
                    status: res.status,
                    headers: res.headers,
                    json: wrapBodyReader(res, 'json'),
                    blob: wrapBodyReader(res, 'blob')
                };
            },
            function(err) {
                clearTimer();
                if (timedOut) throw makeTimeoutError(err);
                throw err;
            }
        );
    }

    function handleGlobalError(message, err) {
        if (isBenignError(message, err)) return;
        console.error('Unhandled error:', err || message);
        showGlobalErrorNotice(); // ponytail: no-op while a notice is up, which dedupes error loops
    }

    window.addEventListener('error', function(e) {
        handleGlobalError(e.message, e.error);
    });
    window.addEventListener('unhandledrejection', function(e) {
        var r = e.reason;
        handleGlobalError(r && r.message, r);
    });

    return {
        readReducedMotion: readReducedMotion,
        scrollBehavior: scrollBehavior,
        showToast: showToast,
        showConfirmModal: showConfirmModal,
        showSessionExpired: showSessionExpired,
        renderAuthChoice: renderAuthChoice,
        renderEmailForm: renderEmailForm,
        initNavLogin: initNavLogin,
        initLogout: initLogout,
        initNavUnread: initNavUnread,
        setNavUnreadCount: setNavUnreadCount,
        refreshNavUnread: refreshNavUnread,
        initBackToTop: initBackToTop,
        initFooterYear: initFooterYear,
        initThemeToggle: initThemeToggle,
        toggleTheme: toggleTheme,
        getEffectiveTheme: getEffectiveTheme,
        formatAge: formatAge,
        fetchWithTimeout: fetchWithTimeout
    };
})();

var formatAge = CritiqueUI.formatAge;
if (typeof window !== 'undefined') {
    window.CritiqueUI = CritiqueUI;
    window.formatAge = formatAge;
}
