// Test-only harness: executes every <script> a frontend page declares (inline
// blocks and local /static/*.js assets) inside a minimal DOM stub and returns
// the HTML the page actually produced.
//
// It exists so pytest can assert on the real rendering boundary (the string that
// gets assigned to innerHTML) instead of on an isolated helper function.
//
// Usage: node frontend_render_harness.js <scenario.json>
//   {
//     "page": "C:/.../frontend/discover.html",
//     "calls": [
//       { "fn": "showProjects", "args": [[ {...} ]] },
//       { "clickCreatedContaining": "Continue with email" },
//       { "dispatchDocumentClickCreated": "Continue with email" },
//       { "checkInput": {"name": "clarity", "value": "very_clear"} },
//       { "dispatchEventId": "project-form", "eventType": "input" },
//       { "submitId": "response-form" },
//       { "evaluate": "formatAge('2026-09-24T10:00:00Z')", "as": "age" }
//     ],
//     "fetch": { "/api/projects/?": { "status": 200, "body": { ... } } },
//     "sessionStorage": { "critique_project_draft": "{...}" },
//     "location": "/project/1/results",
//     "read": { "byId": "content" }   // or { "created": true }
//   }
//
// Prints a single JSON object on stdout:
//   { errors: [], html, created, createdMeta, flags, requests, storage, ids, values, focused }
// `created`/`createdMeta` only contain elements that are actually attached to
// the document (a node the page built but never appended is never shown to
// anyone); `createdMeta` exposes reflected properties (href, type, name,
// className) of those elements; `flags` maps element ids to visibility state;
// `requests` lists every fetch issued after setup; `storage` is a dump of
// sessionStorage/localStorage after the calls.

'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

// Faithful model of the HTML fragment serialization the browser performs for a
// text node: &, nbsp, < and > are escaped, quotes are NOT. This is what made
// the original textContent->innerHTML helper unsafe inside attributes.
function serializeText(value) {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/\u00A0/g, '&nbsp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function detachChildren(el) {
  (el.children || []).forEach((child) => {
    if (child) child.parentNode = null;
  });
  el.children = [];
}

// The last element the page moved to with .focus(). Focus management is part
// of the auth UX (each screen moves a keyboard user to its heading or first
// field), so the harness records it instead of throwing the call away.
let focusedElement = null;
let capturedDownloads = null;

// ------------------------------------------------------------------
// innerHTML hydration
//
// Assigning innerHTML parses the markup far enough to make the created
// elements real children: ids are registered, classes are set, and
// void tags are honoured. That is what lets document.getElementById and
// querySelectorAll('input, textarea, button') see the markup a page
// built (issue #238) instead of fabricating answers that always succeed.
// ------------------------------------------------------------------
let harnessElements = null;

const VOID_TAGS = new Set(['img', 'br', 'hr', 'meta', 'link', 'input']);

function matchesSimpleSelector(el, part) {
  if (!el) return false;
  if (part.startsWith('.')) {
    return !!(el.classList && el.classList.contains(part.slice(1)));
  }
  if (part.startsWith('#')) {
    return el.id === part.slice(1);
  }
  // `tag[attr="value"]` and `[attr="value"]`: pages reach for the submit button
  // of a form this way, and a null result there makes a real page throw.
  const attribute = /^([a-zA-Z][\w-]*)?\[([\w-]+)(?:=["']?([^\]"']*)["']?)?\]$/.exec(part);
  if (attribute) {
    const [, tag, name, value] = attribute;
    if (tag && (!el.tagName || el.tagName.toLowerCase() !== tag.toLowerCase())) return false;
    // `type`, `name`, `value` and `placeholder` are stored as properties by the
    // markup parser, so read the attribute and fall back to the property.
    const fromAttribute = el.getAttribute ? el.getAttribute(name) : null;
    const actual = fromAttribute === null || fromAttribute === undefined ? el[name] : fromAttribute;
    if (actual === null || actual === undefined) return false;
    return value === undefined || String(actual) === value;
  }
  return (
    el.tagName &&
    el.tagName.toLowerCase() === part.toLowerCase()
  );
}

function queryHydrated(scope, selector) {
  const out = [];
  const parts = String(selector || '')
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);
  if (!parts.length) return out;
  const walk = (node) => {
    (node.children || []).forEach((child) => {
      for (const part of parts) {
        if (matchesSimpleSelector(child, part)) {
          if (out.indexOf(child) === -1) out.push(child);
          break;
        }
      }
      walk(child);
    });
  };
  if (scope) walk(scope);
  return out;
}

function hydrateElement(parent, html) {
  const source = String(html || '');
  if (!source) return;
  const stack = [parent];
  const tagRe = /<(\/?)([a-zA-Z][a-zA-Z0-9-]*)([^<>]*)>/g;
  let m;
  while ((m = tagRe.exec(source)) !== null) {
    const closing = m[1] === '/';
    const tagName = m[2].toLowerCase();
    const attrText = m[3] || '';
    if (closing) {
      // Pop back to the matching open tag; ignore unmatched closers.
      for (let i = stack.length - 1; i > 0; i -= 1) {
        if (stack[i].tagName && stack[i].tagName.toLowerCase() === tagName) {
          stack.length = i;
          break;
        }
      }
      continue;
    }
    const child = makeElement(tagName);
    const attrRe =
      /([a-zA-Z-][a-zA-Z0-9-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
    let attr;
    while ((attr = attrRe.exec(attrText)) !== null) {
      const name = attr[1].toLowerCase();
      const value =
        attr[2] !== undefined
          ? attr[2]
          : attr[3] !== undefined
            ? attr[3]
            : attr[4] !== undefined
              ? attr[4]
              : '';
      if (name === 'id') {
        child.id = value || '';
        if (value && harnessElements) {
          // A hydrated element is the real thing: prefer it if a test asked
          // for this id before the markup was parsed.
          harnessElements.set(value, child);
        }
      } else if (name === 'class') {
        child.className = value;
      } else if (name === 'disabled') {
        child.disabled = true;
      } else if (name === 'hidden') {
        child.hidden = true;
      } else if (name === 'checked') {
        child.checked = true;
      } else if (name === 'value') {
        child.value = value;
      } else if (name === 'name') {
        child.name = value;
      } else if (name === 'placeholder') {
        child.placeholder = value;
      } else if (name === 'type') {
        child.type = value;
      } else if (name === 'maxlength') {
        child.maxLength = Number(value) || 0;
      } else {
        child.setAttribute(name, value);
      }
    }
    const stackTop = stack[stack.length - 1];
    stackTop.appendChild(child);
    if (!VOID_TAGS.has(tagName) && !/\/\s*>$/.test(m[0])) {
      stack.push(child);
    }
  }
}

function makeElement(tagName, created) {
  const state = { html: null, text: '' };
  // Classes are real state: pages open and close UI by toggling a class (the
  // mobile nav, for one) and then read it back, so a no-op classList would hide
  // the very state the tests are trying to observe.
  const classes = new Set();

  const el = {
    tagName: String(tagName || 'div').toUpperCase(),
    value: '',
    checked: false,
    disabled: false,
    id: '',
    style: {},
    dataset: {},
    attributes: {},
    children: [],
    parentNode: null,
    // In the real DOM `hidden` reflects the attribute in both directions, and
    // pages rely on that: some toggle it as a property, others through
    // setAttribute/removeAttribute, and the markup parser sets the attribute.
    get hidden() {
      return 'hidden' in this.attributes;
    },
    set hidden(value) {
      if (value) this.setAttribute('hidden', '');
      else this.removeAttribute('hidden');
    },
    classList: {
      add(...names) {
        names.forEach((name) => name && classes.add(name));
      },
      remove(...names) {
        names.forEach((name) => classes.delete(name));
      },
      // Returns the resulting state like the DOM does, which is what callers
      // use to report whether the panel they toggled is now open.
      toggle(name, force) {
        const turnOn = force === undefined ? !classes.has(name) : !!force;
        if (turnOn) classes.add(name);
        else classes.delete(name);
        return turnOn;
      },
      contains(name) {
        return classes.has(name);
      },
      get length() {
        return classes.size;
      },
    },
    setAttribute(k, v) {
      if (k === 'class') {
        el.className = v;
        return;
      }
      this.attributes[k] = v;
    },
    getAttribute(k) {
      if (k === 'class') return el.className || null;
      return k in this.attributes ? this.attributes[k] : null;
    },
    removeAttribute(k) {
      if (k === 'class') {
        el.className = '';
        return;
      }
      delete this.attributes[k];
    },
    hasAttribute(k) {
      return k in this.attributes;
    },
    // The markup this element owns, without anything it may have appended:
    // used for assertions and for locating the element a test wants to act on.
    ownInnerHTML() {
      return state.html !== null ? state.html : serializeText(state.text);
    },
    // Clears only the markup this element owns, leaving nodes the page
    // appended alone. The capture reset uses this instead of assigning
    // innerHTML: that reset is harness bookkeeping, not something a page does,
    // and now that ids nest for real (so a click can reach an ancestor's
    // listener) wiping children would destroy persistent UI built during load,
    // such as the injected nav login menu.
    resetMarkup() {
      state.html = null;
      state.text = '';
    },
    contains(other) {
      let node = other;
      const seen = new Set();
      while (node && !seen.has(node)) {
        if (node === this) return true;
        seen.add(node);
        node = node.parentNode;
      }
      return false;
    },
    appendChild(child) {
      this.children.push(child);
      if (child) child.parentNode = this;
      return child;
    },
    insertBefore(child, ref) {
      if (!ref) return this.appendChild(child);
      const i = this.children.indexOf(ref);
      if (i < 0) return this.appendChild(child);
      this.children.splice(i, 0, child);
      if (child) child.parentNode = this;
      return child;
    },
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      if (child && child.parentNode === this) child.parentNode = null;
      return child;
    },
    handlers: [],
    addEventListener(type, fn) {
      this.handlers.push({ type, fn });
    },
    removeEventListener() {},
    dispatchEvent() {
      return true;
    },
    querySelector(sel) {
      const found = queryHydrated(el, sel);
      return found.length ? found[0] : null;
    },
    querySelectorAll(sel) {
      return queryHydrated(el, sel);
    },
    focus() { focusedElement = el; },
    blur() {},
    click() {
      if (capturedDownloads && this.tagName === 'A') {
        capturedDownloads.push({ href: this.href, download: this.download });
      }
    },
    reset() {},
    scrollIntoView() {},
    remove() {
      if (this.parentNode && this.parentNode.removeChild) {
        this.parentNode.removeChild(this);
      }
      this.parentNode = null;
    },
    getBoundingClientRect() {
      return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 };
    },
  };

  Object.defineProperties(el, {
    // Kept in sync with classList so pages (and tests) see one source of truth.
    className: {
      configurable: true,
      enumerable: true,
      get() {
        return Array.from(classes).join(' ');
      },
      set(value) {
        classes.clear();
        String(value === null || value === undefined ? '' : value)
          .split(/\s+/)
          .filter(Boolean)
          .forEach((name) => classes.add(name));
      },
    },
    innerHTML: {
      configurable: true,
      enumerable: true,
      get() {
        return state.html !== null ? state.html : serializeText(state.text);
      },
      set(value) {
        state.html = value === null || value === undefined ? '' : String(value);
        // Faithful to the browser: assigning innerHTML replaces the element's
        // children, so the old ones leave the document (their click targets are
        // detached by the time outer listeners run).
        detachChildren(el);
        hydrateElement(el, state.html);
      },
    },
    textContent: {
      configurable: true,
      enumerable: true,
      get() {
        return state.text;
      },
      set(value) {
        state.text = value === null || value === undefined ? '' : String(value);
        state.html = null;
        detachChildren(el);
      },
    },
    innerText: {
      configurable: true,
      enumerable: true,
      get() {
        return state.text;
      },
      set(value) {
        state.text = value === null || value === undefined ? '' : String(value);
        state.html = null;
        detachChildren(el);
      },
    },
  });

  if (created) created.push(el);
  return el;
}

function makeStorage() {
  const map = new Map();
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
    clear() {
      map.clear();
    },
    key(i) {
      return Array.from(map.keys())[i] === undefined ? null : Array.from(map.keys())[i];
    },
    get length() {
      return map.size;
    },
  };
}

function makeFetch(routes) {
  const requests = [];
  const fetchImpl = function fetch(url, options) {
    const target = String(url);
    const request = {
      url: target,
      method: (options && options.method) || 'GET',
      body: options && options.body ? String(options.body) : '',
      credentials: options && options.credentials ? options.credentials : null,
    };
    // Keep the historical request shape for callers that send no headers.
    if (options && options.headers !== undefined && options.headers !== null) {
      request.headers = options.headers;
    }
    requests.push(request);
    const key = Object.keys(routes).find((k) => target.indexOf(k) !== -1);
    let spec = key ? routes[key] : { status: 404, body: {} };
    // A route can also be a list of responses consumed in order, which models
    // a first send followed by a rejected resend.
    if (Array.isArray(spec)) spec = spec.length > 1 ? spec.shift() : spec[0];
    // A scenario may simulate the server never being reached (offline, DNS
    // failure, browser refusing the request) with a rejected promise.
    if (spec && spec.networkError) {
      const error = new Error(spec.message || 'Failed to fetch');
      return Promise.reject(error);
    }
    // A scenario can leave a request in flight to observe the sending state.
    if (spec.pending) return new Promise(() => {});
    const status = spec.status || 200;
    return Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: () => Promise.resolve(spec.body),
      text: () => Promise.resolve(JSON.stringify(spec.body)),
      blob: () => Promise.resolve(new Blob([
        typeof spec.body === 'string' ? spec.body : JSON.stringify(spec.body),
      ])),
      headers: {
        get(name) {
          const headers = spec.headers || {};
          const key = Object.keys(headers).find(
            (headerName) => headerName.toLowerCase() === String(name).toLowerCase()
          );
          return key ? headers[key] : null;
        },
      },
    });
  };
  fetchImpl.requests = requests;
  return fetchImpl;
}

// Executes every <script> the page declares, in document order: inline blocks
// and local /static/*.js assets (so shared helpers such as ui.js are the real
// ones under test). External URLs are skipped.
function repoRootFor(pagePath) {
  let dir = path.dirname(path.resolve(pagePath));
  for (let i = 0; i < 8; i++) {
    if (fs.existsSync(path.join(dir, 'static', 'ui.js'))) return dir;
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return process.cwd();
}

function pageScripts(html, root) {
  const out = [];
  const re = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
  let m;
  while ((m = re.exec(html)) !== null) {
    const attrs = m[1] || '';
    // JSON-LD is a data block; browsers do not execute it as JavaScript.
    const typeMatch = attrs.match(/\btype\s*=\s*["']([^"']+)["']/i);
    if (typeMatch && typeMatch[1].trim().toLowerCase() === 'application/ld+json') continue;
    const srcMatch = attrs.match(/\bsrc\s*=\s*["']([^"']+)["']/i);
    if (srcMatch) {
      const src = srcMatch[1].split('?')[0];
      if (!/^(https?:)?\/\//i.test(src) && src.startsWith('/')) {
        const file = path.join(root, src.replace(/^\/+/, ''));
        if (fs.existsSync(file)) {
          out.push({ label: src, code: fs.readFileSync(file, 'utf8') });
        } else {
          out.push({ label: src, missing: true });
        }
      }
      continue;
    }
    if (m[2].trim()) out.push({ label: 'inline', code: m[2] });
  }
  return out;
}

function settle(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function main() {
  const scenarioPath = process.argv[2];
  if (!scenarioPath) throw new Error('scenario path required');
  // Strip a possible UTF-8 BOM (Windows editors add one) before parsing.
  const scenario = JSON.parse(fs.readFileSync(scenarioPath, 'utf8').replace(/^﻿/, ''));

  const html = fs.readFileSync(scenario.page, 'utf8').replace(/^﻿/, '');
  const errors = [];
  const created = [];
  const downloads = [];
  capturedDownloads = downloads;
  const objectUrls = [];
  const revokedObjectUrls = [];
  const urlApi = URL;
  urlApi.createObjectURL = function (blob) {
    const url = `blob:render-harness/${objectUrls.length + 1}`;
    objectUrls.push({ url, blob });
    return url;
  };
  urlApi.revokeObjectURL = function (url) {
    revokedObjectUrls.push(url);
  };
  const elements = new Map();
  harnessElements = elements;

  const documentHandlers = [];

  // Radio-group state lives here, not in element objects: the feedback form's
  // inputs are produced by innerHTML strings, so there is no element to flip.
  // document.querySelector('input[name="..."]:checked') reads from this map.
  const checkedInputs = new Map();

  // A radio the page cannot hold in an element object (its markup came from an
  // innerHTML string) is answered through this proxy, whose checked state is
  // the harness-level radio-group map -- same read/write behaviour as the DOM.
  const inputProxy = (name, value) => ({
    tagName: 'INPUT',
    type: 'radio',
    name,
    get value() {
      return value;
    },
    get checked() {
      return checkedInputs.get(name) === value;
    },
    set checked(v) {
      if (v) checkedInputs.set(name, value);
      else if (checkedInputs.get(name) === value) checkedInputs.delete(name);
    },
  });

  const documentStub = {
    documentElement: null,
    body: null,
    cookie: 'critique_csrf=test-token',
    hidden: false,
    title: '',
    readyState: 'complete',
    getElementById(id) {
      if (!elements.has(id)) {
        const el = makeElement('div');
        elements.set(id, el);
        // Mirror the browser: an element with an id is in the document, so it
        // has a parent and can take part in layout/manipulation.
        if (documentStub.body) documentStub.body.appendChild(el);
      }
      return elements.get(id);
    },
    createElement(tag) {
      return makeElement(tag, created);
    },
    createTextNode(text) {
      return { nodeValue: text };
    },
    querySelector(sel) {
      // Narrow but real: the only attribute selectors any page uses are on the
      // feedback form's radios, whose group state has no element object here.
      const m = /^input\[name="([^"]+)"\](?:\[value="([^"]*)"\])?(:checked)?$/.exec(String(sel || ''));
      if (m) {
        const name = m[1];
        const value = m[2];
        if (m[3] === ':checked') {
          if (!checkedInputs.has(name)) return null;
          return inputProxy(name, checkedInputs.get(name));
        }
        if (value !== undefined) return inputProxy(name, value);
        return checkedInputs.has(name) ? inputProxy(name, checkedInputs.get(name)) : null;
      }
      const found = documentStub.body ? queryHydrated(documentStub.body, sel) : [];
      return found.length ? found[0] : null;
    },
    querySelectorAll(sel) {
      const m = /^input\[name="([^"]+)"\](?:\[value="([^"]*)"\])?(:checked)?$/.exec(String(sel || ''));
      if (m) {
        const name = m[1];
        const value = m[2];
        if (m[3] === ':checked') {
          return checkedInputs.has(name) ? [inputProxy(name, checkedInputs.get(name))] : [];
        }
        if (value !== undefined) return [inputProxy(name, value)];
        return checkedInputs.has(name) ? [inputProxy(name, checkedInputs.get(name))] : [];
      }
      return documentStub.body ? queryHydrated(documentStub.body, sel) : [];
    },
    addEventListener(type, fn) {
      documentHandlers.push({ type, fn });
    },
    removeEventListener() {},
    write() {},
  };
  documentStub.body = makeElement('body');
  documentStub.documentElement = makeElement('html');
  if (
    scenario.documentElementAttributes &&
    typeof scenario.documentElementAttributes === 'object'
  ) {
    Object.keys(scenario.documentElementAttributes).forEach((name) => {
      documentStub.documentElement.setAttribute(
        name,
        String(scenario.documentElementAttributes[name])
      );
    });
  }

  // scenario.location may carry a query string ("/project/1?resume=feedback"):
  // pages branch on window.location.search (the auth resume flags), so it has
  // to reach them the way a real URL would -- pathname stays clean, because
  // pages also derive ids from it.
  const rawLocation = scenario.location || '/';
  const queryAt = rawLocation.indexOf('?');
  const locationPathname = queryAt === -1 ? rawLocation : rawLocation.slice(0, queryAt);
  const locationSearch = queryAt === -1 ? '' : rawLocation.slice(queryAt);

  const locationAssignments = [];
  const locationStub = {
    pathname: locationPathname,
    search: locationSearch,
    hash: '',
    origin: 'http://testserver',
    protocol: 'http:',
    host: 'testserver',
    href: 'http://testserver/',
    assign(url) {
      const target = String(url);
      locationAssignments.push(target);
      try {
        this.href = new URL(target, 'http://testserver/').href;
      } catch (e) {
        this.href = target;
      }
    },
    replace(url) {
      this.assign(url);
    },
    reload() {},
  };
  const historyStub = {
    replaceState() {},
    pushState() {},
    back() {},
  };

  const localStorage = makeStorage();
  if (scenario.localStorage && typeof scenario.localStorage === 'object') {
    Object.keys(scenario.localStorage).forEach((k) => {
      localStorage.setItem(k, scenario.localStorage[k]);
    });
  }
  const sessionStorage = makeStorage();
  if (scenario.sessionStorage && typeof scenario.sessionStorage === 'object') {
    Object.keys(scenario.sessionStorage).forEach((k) => {
      sessionStorage.setItem(k, scenario.sessionStorage[k]);
    });
  }

  const analyticsStub = {
    trackEvent() {},
    pageView() {},
    track() {},
  };

  // Captured user-mechanics side effects: clipboard writes and popups opened
  // by a click. Both are how sharing actually reaches the outside world, so
  // tests assert on what was really written/opened rather than on markup.
  const clipboardWrites = [];
  const opened = [];

  const windowStub = {
    location: locationStub,
    history: historyStub,
    localStorage,
    sessionStorage,
    document: documentStub,
    CritiqueAnalytics: analyticsStub,
    URL: urlApi,
    URLSearchParams,
    addEventListener() {},
    removeEventListener() {},
    open(url, target, features) {
      opened.push({ url, target, features });
      return null;
    },
    scrollTo() {},
    matchMedia(query) {
      let matches = false;
      if (scenario.matchMedia && typeof scenario.matchMedia === 'object' && query in scenario.matchMedia) {
        matches = !!scenario.matchMedia[query];
      } else if (scenario.prefersColorScheme === 'dark' && query === '(prefers-color-scheme: dark)') {
        matches = true;
      }
      return { matches, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} };
    },
    getComputedStyle() {
      return { getPropertyValue() { return ''; } };
    },
    requestAnimationFrame(fn) {
      return setTimeout(fn, 0);
    },
    cancelAnimationFrame(id) {
      clearTimeout(id);
    },
    navigator: {
      clipboard: scenario.clipboard === false ? null : {
        writeText(text) {
          if (scenario.clipboardReject) {
            return Promise.reject(new Error('Clipboard write rejected'));
          }
          clipboardWrites.push(String(text));
          return Promise.resolve();
        },
      },
      userAgent: 'test-harness',
    },
  };

  const fetchStub = makeFetch(scenario.fetch || {});

  // --- event plumbing -----------------------------------------------------
  const eventPathOf = (target) => {
    const path = [];
    const seen = new Set();
    let node = target;
    while (node && !seen.has(node)) {
      path.push(node);
      seen.add(node);
      node = node.parentNode;
    }
    path.push(documentStub, windowStub);
    return path;
  };

  const eventOptionsOf = (call) => {
    const nested = (call && (call.click || call.event || call.eventInit || call.clickOptions)) || {};
    const pick = (name, fallback) => {
      if (call && call[name] !== undefined) return call[name];
      if (nested && nested[name] !== undefined) return nested[name];
      return fallback;
    };
    return {
      button: Number(pick('button', pick('clickButton', 0))) || 0,
      ctrlKey: !!pick('ctrlKey', false),
      metaKey: !!pick('metaKey', false),
      shiftKey: !!pick('shiftKey', false),
      altKey: !!pick('altKey', false),
    };
  };

  const makeEvent = (type, target, path, options) => {
    const opts = options || {};
    return {
      type,
      bubbles: type === 'click' || type === 'submit',
      cancelable: true,
      defaultPrevented: false,
      propagationStopped: false,
      target,
      button: typeof opts.button === 'number' ? opts.button : 0,
      ctrlKey: !!opts.ctrlKey,
      metaKey: !!opts.metaKey,
      shiftKey: !!opts.shiftKey,
      altKey: !!opts.altKey,
      preventDefault() {
        this.defaultPrevented = true;
      },
      stopPropagation() {
        this.propagationStopped = true;
      },
      composedPath() {
        return path;
      },
    };
  };
  const clicks = [];
  const recordClick = (event, target) => {
    clicks.push({
      id: (target && target.id) || null,
      tag: (target && target.tagName) || null,
      type: event.type,
      button: event.button,
      ctrlKey: event.ctrlKey,
      metaKey: event.metaKey,
      shiftKey: event.shiftKey,
      altKey: event.altKey,
      defaultPrevented: event.defaultPrevented,
      propagationStopped: event.propagationStopped,
    });
  };

  const bubbleToDocument = (event, errs) => {
    try {
      documentHandlers
        .filter((h) => h.type === event.type)
        .forEach((h) => h.fn(event));
    } catch (e) {
      errs.push(`document ${event.type}: ${e && e.message ? e.message : String(e)}`);
    }
  };

  // A real click bubbles from the target's parent up to the document, and every
  // listener on the way sees it unless a handler stopped propagation. The
  // target's own listeners have already run, so the walk starts above it.
  const bubbleAlongPath = (event, errs) => {
    for (const node of event.composedPath()) {
      if (event.propagationStopped) return;
      if (node === event.target) continue;
      const handlers = node === documentStub
        ? documentHandlers
        : (node && node.handlers) || [];
      handlers
        .filter((h) => h.type === event.type)
        .forEach((h) => {
          try {
            h.fn(event);
          } catch (e) {
            errs.push(`bubble ${event.type}: ${e && e.message ? e.message : String(e)}`);
          }
        });
    }
  };

  const sandbox = {
    document: documentStub,
    window: windowStub,
    location: locationStub,
    history: historyStub,
    localStorage,
    sessionStorage,
    navigator: windowStub.navigator,
    fetch: fetchStub,
    setTimeout(fn, ms) {
      const delay = Math.min(Number(ms) || 0, 2);
      return setTimeout(fn, delay);
    },
    clearTimeout(id) {
      clearTimeout(id);
    },
    setInterval() {
      return 0;
    },
    clearInterval() {},
    queueMicrotask(fn) {
      queueMicrotask(fn);
    },
    requestAnimationFrame(fn) {
      return setTimeout(fn, 0);
    },
    cancelAnimationFrame(id) {
      clearTimeout(id);
    },
    console,
    URL: urlApi,
    URLSearchParams,
    Blob,
    CritiqueAnalytics: analyticsStub,
    CritiqueUI: {
      showToast() {},
      showConfirmModal() {},
      showLoginModal() {},
    },
    trackPageView() {},
    trackEvent() {},
    alert() {},
    confirm() {
      return true;
    },
    prompt() {
      return '';
    },
  };

  const ctx = vm.createContext(sandbox);

  // Give the ids that exist in the page markup their real nesting. The stub
  // otherwise creates every element on demand as a flat child of <body>, which
  // meant a click on #login-btn could never reach the #navbar-nav listener that
  // closes the mobile menu -- so bugs that only appear through ancestor
  // bubbling (mobile login menu collapsing the instant it opened) could be
  // neither reproduced nor caught here. Script and style bodies are skipped:
  // they contain markup-shaped strings that are not part of the document.
  const VOID_TAGS = new Set([
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta',
    'param', 'source', 'track', 'wbr',
    // inline SVG fragments that are never explicitly closed
    'path', 'circle', 'rect', 'line', 'polyline', 'polygon', 'ellipse', 'use', 'stop',
  ]);

  const buildIdTree = (source) => {
    const text = source.replace(/<!--[\s\S]*?-->/g, '');
    const tagRe = /<\s*(\/?)\s*([a-zA-Z][a-zA-Z0-9]*)((?:"[^"]*"|'[^']*'|[^>])*?)(\/?)\s*>/g;
    const stack = [{ tag: 'body', el: documentStub.body }];
    const parentOf = () => {
      for (let i = stack.length - 1; i >= 0; i--) if (stack[i].el) return stack[i].el;
      return documentStub.body;
    };
    let m;
    while ((m = tagRe.exec(text))) {
      const closing = m[1] === '/';
      const tag = m[2].toLowerCase();
      const attrs = m[3] || '';
      const selfClosing = m[4] === '/' || VOID_TAGS.has(tag);

      if (closing) {
        // Pop up to the matching open tag; unclosed tags in the source are
        // dropped along the way, the way a browser's parser recovers.
        for (let i = stack.length - 1; i > 0; i--) {
          if (stack[i].tag === tag) {
            stack.length = i;
            break;
          }
        }
        continue;
      }

      if (tag === 'script' || tag === 'style') {
        const end = text.indexOf('</' + tag, tagRe.lastIndex);
        if (end !== -1) tagRe.lastIndex = end;
        if (!selfClosing) stack.push({ tag, el: null });
        continue;
      }

      const idMatch = /\sid\s*=\s*["']([^"']+)["']/.exec(attrs);
      const classMatch = /\sclass\s*=\s*["']([^"']*)["']/.exec(attrs);
      let el = null;
      if (idMatch && !elements.has(idMatch[1]) && !selfClosing) {
        el = makeElement(tag);
        el.id = idMatch[1];
        if (classMatch) el.className = classMatch[1];
        // Honour the real hidden attribute: it is page-visible state (the
        // expired-link notice ships hidden and is revealed by script).
        if (/(^|\s)hidden(\s|=|$)/.test(attrs)) el.hidden = true;
        // The static parser only keeps id/class/hidden by default, but dialog
        // semantics and form-control types are page-visible state that render
        // tests need to observe on the real element.
        const observableAttrs = [
          'role', 'aria-label', 'aria-modal', 'aria-expanded', 'aria-pressed',
          'aria-busy', 'aria-live', 'aria-invalid', 'aria-describedby',
          'type', 'name', 'placeholder', 'value',
        ];
        observableAttrs.forEach((name) => {
          const match = new RegExp('\\s' + name + '\\s*=\\s*(["\'])(.*?)\\1', 'i').exec(attrs);
          if (!match) return;
          if (name === 'type') el.type = match[2];
          else if (name === 'name') el.name = match[2];
          else if (name === 'placeholder') el.placeholder = match[2];
          else if (name === 'value') el.value = match[2];
          else el.setAttribute(name, match[2]);
        });
        elements.set(idMatch[1], el);
        parentOf().appendChild(el);
      }

      // Opt-in (scenario.keepSubmitButtons): a submit button has no id, but a page
      // reaches it through form.querySelector('button[type="submit"]') before it
      // sends its request. Keep it as a child of its form so that lookup answers.
      if (!el && scenario.keepSubmitButtons && tag === 'button' && !selfClosing) {
        const typeMatch = /\stype\s*=\s*["']([^"']*)["']/.exec(attrs);
        if (typeMatch && typeMatch[1] === 'submit') {
          el = makeElement(tag);
          el.type = 'submit';
          if (classMatch) el.className = classMatch[1];
          parentOf().appendChild(el);
        }
      }

      if (!selfClosing) stack.push({ tag, el });
    }
  };

  buildIdTree(html);

  const blocks = pageScripts(html, repoRootFor(scenario.page));
  blocks.forEach((block, i) => {
    if (block.missing) {
      errors.push(`script ${block.label}: file not found`);
      return;
    }
    try {
      vm.runInContext(block.code, ctx, { filename: `${scenario.page}#${block.label}-${i + 1}` });
    } catch (e) {
      errors.push(`script ${i + 1}: ${e && e.message ? e.message : String(e)}`);
    }
  });

  const toasts = [];
  const ui = sandbox.CritiqueUI;
  if (ui && typeof ui.showToast === 'function') {
    const showToast = ui.showToast;
    ui.showToast = function (message, type) {
      toasts.push({ message, type });
      return showToast.call(this, message, type);
    };
  }
  windowStub.CritiqueUI = sandbox.CritiqueUI;

  // Let page-initiated async work (loaders, auth checks) settle, then reset the
  // capture buffers so only the invoked render call is measured. Keep the
  // page-init requests separately so tests can assert on startup behavior
  // (for example that a logged-out page never asks for maker data).
  await settle(50);
  const initialRequests = fetchStub.requests.slice();
  created.length = 0;
  fetchStub.requests.length = 0;
  elements.forEach((el) => {
    el.resetMarkup();
  });

  const calls = scenario.calls || [];
  // Values read back from the page (see the `evaluate` call type).
  const values = {};
  for (const call of calls) {
    if (call.setValuePlaceholder) {
      const { placeholder, value } = call.setValuePlaceholder;
      const target = created.find((el) => el.placeholder === placeholder);
      if (!target) {
        errors.push(`setValue: no created element with placeholder ${JSON.stringify(placeholder)}`);
      } else {
        target.value = value;
      }
      continue;
    }

    // Pick a radio: group state only (one value per name), like the DOM.
    if (call.checkInput) {
      const { name, value } = call.checkInput;
      if (!name || value === undefined || value === null) {
        errors.push('checkInput: needs {name, value}');
      } else {
        checkedInputs.set(name, value);
      }
      continue;
    }

    // Fire an ordinary DOM event (input/change most often) on a page element.
    // The target's own handlers run first, then the event bubbles, as in a browser.
    if (call.dispatchEventId || call.dispatchEventCreated) {
      const type = call.eventType || 'input';
      let target = null;
      let label = '';
      if (call.dispatchEventId) {
        label = `#${call.dispatchEventId}`;
        target = elements.get(call.dispatchEventId) || null;
      } else {
        label = JSON.stringify(call.dispatchEventCreated);
        target = created.find(
          (el) => String(el.ownInnerHTML ? el.ownInnerHTML() : '').indexOf(call.dispatchEventCreated) !== -1
        );
      }
      if (!target) {
        errors.push(`${type}: no element for ${label}`);
        continue;
      }
      const handlers = (target.handlers || []).filter((h) => h.type === type);
      if (!handlers.length) {
        errors.push(`${type}: no ${type} handler on ${label}`);
        continue;
      }
      const event = makeEvent(type, target, eventPathOf(target));
      event.bubbles = true;
      try {
        handlers.forEach((h) => h.fn(event));
      } catch (e) {
        errors.push(`${type}: ${e && e.message ? e.message : String(e)}`);
      }
      if (!event.propagationStopped) bubbleAlongPath(event, errors);
      await settle(0);
      continue;
    }

    const wantsClick = call.clickCreatedContaining || call.clickId;
    const wantsSubmit = call.submitCreatedContaining || call.submitId;
    if (wantsClick || wantsSubmit) {
      const type = wantsSubmit ? 'submit' : 'click';
      let target = null;
      let label = '';
      if (call.submitId) {
        // A form submit fired by the form itself, so its own submit listener runs.
        label = `#${call.submitId}`;
        target = elements.get(call.submitId) || null;
      } else if (call.clickId) {
        label = `#${call.clickId}`;
        target = elements.get(call.clickId) || null;
      } else {
        const needle = wantsSubmit || call.clickCreatedContaining;
        label = JSON.stringify(needle);
        target = created.find(
          (el) => String(el.ownInnerHTML() || '').indexOf(needle) !== -1
        );
        // A submit is fired by the form, which is the parent of the button.
        if (target && wantsSubmit && target.parentNode && target.parentNode.handlers) {
          target = target.parentNode;
        }
      }
      if (!target) {
        errors.push(`${type}: no element for ${label}`);
        continue;
      }

      // Capture the event path now, exactly as a browser does when it starts
      // dispatching: a re-render triggered by a handler must not rewrite it.
      const path = eventPathOf(target);
      const handlers = target.handlers.filter((h) => h.type === type);
      if (!handlers.length) {
        errors.push(`${type}: no ${type} handler on ${label}`);
        continue;
      }
      const event = makeEvent(type, target, path, eventOptionsOf(call));
      try {
        handlers.forEach((h) => h.fn(event));
      } catch (e) {
        errors.push(`${type}: ${e && e.message ? e.message : String(e)}`);
      }

      // A click (or a form submit) keeps bubbling up the tree unless a handler
      // stopped it.
      if (event.bubbles && !event.propagationStopped) {
        bubbleAlongPath(event, errors);
      }
      if (type === 'click') recordClick(event, target);
      // Let async handlers (fetch -> re-render) settle before the scenario's
      // next action, the way a person waits for the screen to change.
      await settle(0);
      continue;
    }

    // A click that lands straight on the document (i.e. outside the menu).
    if (call.dispatchDocumentClickId || call.dispatchDocumentClickCreated) {
      let target = null;
      let label = '';
      if (call.dispatchDocumentClickId) {
        label = `#${call.dispatchDocumentClickId}`;
        target = elements.get(call.dispatchDocumentClickId) || null;
      } else {
        const needle = call.dispatchDocumentClickCreated;
        label = JSON.stringify(needle);
        target = created.find(
          (el) => String(el.ownInnerHTML() || '').indexOf(needle) !== -1
        );
      }
      if (!target) {
        errors.push(`document click: no element for ${label}`);
        continue;
      }
      const documentClick = makeEvent('click', target, eventPathOf(target), eventOptionsOf(call));
      bubbleToDocument(documentClick, errors);
      recordClick(documentClick, target);
      await settle(0);
      continue;
    }

    if (call.dispatchKeydown) {
      const key = typeof call.dispatchKeydown === 'string' ? call.dispatchKeydown : (call.dispatchKeydown.key || 'Escape');
      const event = { type: 'keydown', key: key };
      documentHandlers.filter((h) => h.type === 'keydown').forEach((h) => {
        try {
          h.fn(event);
        } catch (e) {
          errors.push(`keydown: ${e && e.message ? e.message : String(e)}`);
        }
      });
      await settle(0);
      continue;
    }

    // Read a value straight out of the page -- a pure helper's return value,
    // for example -- instead of having to render it into the DOM first.
    if (call.evaluate) {
      let value;
      try {
        value = vm.runInContext(call.evaluate, ctx);
      } catch (e) {
        errors.push(`evaluate ${call.evaluate}: ${e && e.message ? e.message : String(e)}`);
        continue;
      }
      if (value && typeof value.then === 'function') value = await value;
      values[call.as || call.evaluate] = value;
      continue;
    }

    let fn;
    try {
      fn = vm.runInContext(call.fn, ctx);
    } catch (e) {
      errors.push(`lookup ${call.fn}: ${e && e.message ? e.message : String(e)}`);
      continue;
    }
    if (typeof fn !== 'function') {
      errors.push(`lookup ${call.fn}: not a function (${typeof fn})`);
      continue;
    }
    try {
      const result = fn.apply(null, call.args || []);
      if (result && typeof result.then === 'function') await result;
    } catch (e) {
      errors.push(`call ${call.fn}: ${e && e.message ? e.message : String(e)}`);
    }
  }

  await settle(50);

  const ids = {};
  elements.forEach((el, id) => {
    ids[id] = el.innerHTML;
  });

  // Only elements that are actually in the document count as rendered: a node
  // the page built but never appended is never shown to anyone.
  const isAttached = (el) => {
    let node = el;
    const seen = new Set();
    while (node && !seen.has(node)) {
      if (node === documentStub.body) return true;
      seen.add(node);
      node = node.parentNode;
    }
    return false;
  };
  const rendered = created.filter(isAttached);

  const createdHtml = rendered.map((el) => el.ownInnerHTML()).filter(Boolean);
  const createdMeta = rendered.map((el) => ({
    tag: el.tagName,
    id: el.id,
    className: el.className,
    href: el.href,
    type: el.type,
    name: el.name,
    placeholder: el.placeholder,
    // Form-control state used by the auth flows: a sending button is disabled
    // and marked busy, errors are linked to their input, and the email input
    // advertises its autocomplete/inputmode contract.
    disabled: !!el.disabled,
    autocomplete: el.getAttribute ? el.getAttribute('autocomplete') : null,
    inputMode: el.getAttribute ? el.getAttribute('inputmode') : null,
    ariaInvalid: el.getAttribute ? el.getAttribute('aria-invalid') : null,
    ariaDescribedBy: el.getAttribute ? el.getAttribute('aria-describedby') : null,
    ariaBusy: el.getAttribute ? el.getAttribute('aria-busy') : null,
    ariaLive: el.getAttribute ? el.getAttribute('aria-live') : null,
    role: el.getAttribute ? el.getAttribute('role') : null,
    text: el.textContent,
    // Form-control state: a textarea's content lives in .value, never in
    // textContent, so editable text is only assertable through this.
    value: el.value,
    // Link-safety attributes for external URLs (noopener targeting).
    target: el.target,
    rel: el.rel,
    // Accessible tooltips on share actions, and the element's own markup —
    // for icon spans that is the static inline SVG the page injected.
    title: el.title,
    ariaLabel: el.getAttribute ? el.getAttribute('aria-label') : null,
    html: el.innerHTML,
  }));

  // Visibility/state flags keyed by element id, so tests can assert on things
  // like an open/closed menu rather than on markup alone.
  const flags = {};
  const flagOf = (el) => ({
    hidden: !!el.hidden,
    disabled: !!el.disabled,
    role: el.getAttribute ? el.getAttribute('role') : null,
    ariaExpanded: el.getAttribute ? el.getAttribute('aria-expanded') : null,
    ariaPressed: el.getAttribute ? el.getAttribute('aria-pressed') : null,
    ariaLabel: el.getAttribute ? el.getAttribute('aria-label') : null,
    // Loading placeholders are announced through aria-busy and hidden with
    // display, so tests can assert that a placeholder actually resolved
    // (or was removed on failure) instead of guessing from markup.
    ariaBusy: el.getAttribute ? el.getAttribute('aria-busy') : null,
    display: el.style ? el.style.display || null : null,
    // Classes carry open/closed state (the mobile nav's navbar-nav-open).
    className: el.className || null,
  });
  elements.forEach((el, id) => {
    flags[id] = flagOf(el);
  });
  // Walk the document too: some ids (the injected nav menu) belong to elements
  // the page built before the capture buffers were reset.
  const stack = [documentStub.body];
  const seen = new Set();
  while (stack.length) {
    const node = stack.pop();
    if (!node || seen.has(node)) continue;
    seen.add(node);
    if (node.id) flags[node.id] = flagOf(node);
    (node.children || []).forEach((child) => stack.push(child));
  }

  let out = '';
  const read = scenario.read || {};
  if (read.byId) out = ids[read.byId] || '';
  else if (read.created) out = createdHtml.join('\n');

  const dumpStorage = (storage) => {
    const out = {};
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i);
      out[key] = storage.getItem(key);
    }
    return out;
  };

  process.stdout.write(
    JSON.stringify({
      errors,
      html: out,
      created: createdHtml,
      createdMeta,
      flags,
      requests: fetchStub.requests,
      initialRequests,
      clicks,
      locationAssignments,
      navigations: locationAssignments,
      downloads,
      objectUrls: await Promise.all(objectUrls.map(async (entry) => ({
        url: entry.url,
        content: await entry.blob.text(),
      }))),
      revokedObjectUrls,
      toasts,
      clipboard: clipboardWrites,
      opened,
      storage: { session: dumpStorage(sessionStorage), local: dumpStorage(localStorage) },
      ids,
      values,
      // Which element last received focus, so keyboard-navigation contracts
      // (each auth screen starts at its heading) are testable.
      focused: focusedElement
        ? {
            tag: focusedElement.tagName,
            id: focusedElement.id,
            className: focusedElement.className,
            text: focusedElement.textContent,
          }
        : null,
    })
  );
}

process.on('unhandledRejection', (err) => {
  // Page code we execute may reject; record instead of crashing the harness.
  process.stderr.write(`unhandledRejection: ${err && err.message ? err.message : String(err)}\n`);
});

main().catch((e) => {
  process.stderr.write(`${e && e.stack ? e.stack : String(e)}\n`);
  process.exit(1);
});
