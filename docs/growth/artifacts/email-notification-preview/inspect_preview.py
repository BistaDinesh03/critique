"""Measure the rendered notification email in Chromium.

The reviewing model cannot view images, so this script records objective
layout, typography, overflow, and contrast facts from the exact rendered HTML.
It is read-only: no network calls and no sends.

Usage::

    python docs/growth/artifacts/email-notification-preview/inspect_preview.py before
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]

JS = r"""
() => {
  const out = {};
  const root = document.documentElement;
  out.viewport = { w: window.innerWidth, h: window.innerHeight };
  out.scrollWidth = root.scrollWidth;
  out.clientWidth = root.clientWidth;
  out.horizontalOverflow = root.scrollWidth > root.clientWidth;
  out.colorSchemeMeta = (document.querySelector('meta[name=color-scheme]') || {}).content || null;
  out.hiddenPreheader = !!document.querySelector('div[style*="display:none"], div[style*="display: none"]');
  out.presentationTables = document.querySelectorAll('table[role="presentation"]').length;
  out.allTables = document.querySelectorAll('table').length;

  const parseRgb = (s) => {
    const m = String(s).match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
    return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
  };
  const lum = (rgb) => {
    if (!rgb) return null;
    const c = rgb.map(v => {
      const x = v / 255;
      return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  };
  const ratio = (a, b) => {
    const la = lum(parseRgb(a)), lb = lum(parseRgb(b));
    if (la === null || lb === null) return null;
    const hi = Math.max(la, lb), lo = Math.min(la, lb);
    return Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100;
  };
  const describe = (el, bg) => {
    if (!el) return null;
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return {
      text: (el.textContent || '').trim().slice(0, 100),
      font: cs.fontFamily.split(',')[0].replace(/"/g, ''),
      fontSize: cs.fontSize,
      fontWeight: cs.fontWeight,
      lineHeight: cs.lineHeight,
      color: cs.color,
      contrastOn: bg === 'white' ? ratio(cs.color, 'rgb(255,255,255)') : ratio(cs.color, bg),
      box: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
    };
  };

  const ps = document.querySelectorAll('h1, p');
  out.heading = describe(document.querySelector('h1'), 'rgb(255,255,255)');
  out.paragraphs = Array.from(ps).slice(1).map(p => describe(p, 'rgb(255,255,255)'));

  const a = document.querySelector('a[href*="/project/"]');
  out.cta = describe(a, 'rgb(37,99,235)');
  const cell = a ? a.closest('td') : null;
  const cr = cell ? cell.getBoundingClientRect() : null;
  out.ctaCellWidth = cr ? Math.round(cr.width) : null;
  out.ctaFillsCell = !!(a && cr && a.getBoundingClientRect().width > cr.width - 1);
  out.ctaBoxSizing = a ? getComputedStyle(a).boxSizing : null;

  const pref = document.querySelector('a[href*="email-preferences"]');
  out.preferenceLink = describe(pref, 'rgb(255,255,255)');
  const footerTds = Array.from(document.querySelectorAll('td')).filter(td =>
    (td.textContent || '').includes('You receive this email'));
  out.footerText = footerTds.length ? describe(footerTds[footerTds.length - 1], 'rgb(255,255,255)') : null;

  const wordmark = Array.from(document.querySelectorAll('td')).find(td => {
    const c = getComputedStyle(td);
    return (td.textContent || '').trim() === 'Critique' && c.fontWeight === '700' && c.color === 'rgb(255, 255, 255)';
  });
  out.wordmark = describe(wordmark, 'rgb(37,99,235)');
  out.bodyBackground = getComputedStyle(document.body).backgroundColor;
  out.bodyColorScheme = getComputedStyle(document.body).colorScheme;
  return out;
}
"""


def main() -> None:
    label = sys.argv[1] if len(sys.argv) > 1 else "preview"
    html_path = HERE / f"{label}-email.html"
    html = html_path.read_text(encoding="utf-8")
    logo = ROOT / "static" / "logo.png"

    def serve_logo(route):
        route.fulfill(path=str(logo), content_type="image/png")

    results = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for name, width, scheme in (("desktop", 1280, "light"), ("mobile", 375, "light"), ("desktop-dark", 1280, "dark")):
            context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme)
            page = context.new_page()
            page.route("**/static/logo.png", serve_logo)
            page.set_content(html, wait_until="load")
            results[name] = page.evaluate(JS)
            context.close()
        browser.close()

    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
