"""Measure the rendered redesign in Chromium and print a coarse visual map.

Read-only: no network calls, no sends. Usage::

    python docs/growth/artifacts/email-notification-redesign/inspect_preview.py after
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]

JS = r"""
() => {
  const out = {};
  const root = document.documentElement;
  out.viewport = { w: innerWidth, h: innerHeight };
  out.scrollWidth = root.scrollWidth;
  out.clientWidth = root.clientWidth;
  out.horizontalOverflow = root.scrollWidth > root.clientWidth;
  out.colorSchemeMeta = (document.querySelector('meta[name=color-scheme]')||{}).content || null;
  out.bodyColorScheme = getComputedStyle(document.body).colorScheme;
  out.hiddenPreheader = !!document.querySelector('div[style*="display:none"]');
  out.tables = document.querySelectorAll('table').length;
  out.presentationTables = document.querySelectorAll('table[role=presentation]').length;

  const rgb = (s) => { const m = String(s).match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/); return m ? [+m[1],+m[2],+m[3]] : null; };
  const lum = (v) => { if (!v) return null; const c = v.map(x => { x/=255; return x<=0.03928?x/12.92:Math.pow((x+0.055)/1.055,2.4); }); return 0.2126*c[0]+0.7152*c[1]+0.0722*c[2]; };
  const contrast = (a,b) => { const la=lum(rgb(a)), lb=lum(rgb(b)); if(la===null||lb===null) return null; return Math.round(((Math.max(la,lb)+0.05)/(Math.min(la,lb)+0.05))*100)/100; };
  const find = (text) => Array.from(document.querySelectorAll('p,h1,td,a')).find(el => (el.textContent||'').trim().includes(text) && !el.querySelector('p,h1'));
  const describe = (el, bg) => {
    if (!el) return null;
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    return {
      text: (el.textContent||'').trim().slice(0,90),
      font: cs.fontFamily.split(',')[0].replace(/"/g,''),
      fontSize: cs.fontSize, fontWeight: cs.fontWeight, lineHeight: cs.lineHeight,
      color: cs.color, contrastOn: contrast(cs.color, bg),
      box: {x:Math.round(r.x), y:Math.round(r.y), w:Math.round(r.width), h:Math.round(r.height)}
    };
  };

  out.eyebrow = describe(find('NEW FEEDBACK'), 'rgb(255,255,255)');
  out.headline = describe(document.querySelector('h1'), 'rgb(255,255,255)');
  out.supporting = describe(find('People have taken a look'), 'rgb(255,255,255)');
  out.projectLabel = describe(find('PROJECT'), 'rgb(255,255,255)');
  out.projectTitle = describe(find('My Japanese Learning App'), 'rgb(255,255,255)');
  out.count = describe(find('3 new responses'), 'rgb(255,255,255)');
  out.cta = describe(document.querySelector('a[href*="/project/"]'), 'rgb(37,99,235)');
  out.privacy = describe(find('written feedback is private'), 'rgb(255,255,255)');
  out.reason = describe(find('You received this because'), 'rgb(251,251,249)');
  out.preferenceLink = describe(find('Notification preferences'), 'rgb(251,251,249)');
  out.optOut = describe(find('Turn off notifications'), 'rgb(251,251,249)');
  out.wordmark = describe(find('Critique') && Array.from(document.querySelectorAll('td')).find(td => (td.textContent||'').trim()==='Critique'), 'rgb(255,255,255)');
  out.footerBackground = getComputedStyle(find('You received this because').closest('td')).backgroundColor;
  out.cardBackground = getComputedStyle(document.querySelector('.critique-card')).backgroundColor;
  out.cardBox = (() => { const r=document.querySelector('.critique-card').getBoundingClientRect(); return {x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}; })();
  return out;
}
"""


def ascii_map(path: Path, width: int = 76, height: int = 34) -> str:
    """Coarse luminance map: '@' dark, '.' light, ' ' blank."""
    image = Image.open(path).convert("RGB")
    image.thumbnail((width, height * 2))
    grey = image.convert("L").resize((width, height))
    chars = " .:-=+*#%@"
    rows = []
    for y in range(height):
        rows.append("".join(chars[min(9, (255 - grey.getpixel((x, y))) * 10 // 256)] for x in range(width)))
    return "\n".join(rows)


def main() -> None:
    label = sys.argv[1] if len(sys.argv) > 1 else "after"
    html = (HERE / f"{label}-email.html").read_text(encoding="utf-8")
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
    if "--map" in sys.argv:
        for name in ("desktop", "mobile"):
            print(f"\n--- {name} luminance map ---")
            print(ascii_map(HERE / f"{label}-{name}.png"))


if __name__ == "__main__":
    main()
