import { describe, expect, it } from 'vitest';
import css from '../index.css?raw';

const tsx = import.meta.glob('../**/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;

/** oklch(L C H) -> relative luminance, via OKLab -> linear sRGB. */
function luminance(oklch: string): number {
  const m = oklch.match(/oklch\(\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\)/);
  if (!m) throw new Error(`not an oklch colour: ${oklch}`);
  const [L, C, h] = [Number(m[1]), Number(m[2]), (Number(m[3]) * Math.PI) / 180];
  const a = C * Math.cos(h);
  const b = C * Math.sin(h);
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const mm = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  const clamp = (x: number) => Math.min(1, Math.max(0, x));
  const R = clamp(4.0767416621 * l - 3.3077115913 * mm + 0.2309699292 * s);
  const G = clamp(-1.2684380046 * l + 2.6097574011 * mm - 0.3413193965 * s);
  const B = clamp(-0.0041960863 * l - 0.7034186147 * mm + 1.7076147010 * s);
  return 0.2126 * R + 0.7152 * G + 0.0722 * B;
}

const contrast = (a: string, b: string) => {
  const [ya, yb] = [luminance(a), luminance(b)];
  return (Math.max(ya, yb) + 0.05) / (Math.min(ya, yb) + 0.05);
};

/** Body of the first top-level `selector { ... }` block. */
function block(selector: string): string {
  const start = css.indexOf(`\n${selector} {`);
  if (start < 0) throw new Error(`no ${selector} block`);
  return css.slice(start, css.indexOf('}', start));
}

const variable = (body: string, name: string) => body.match(new RegExp(`${name}:\\s*(oklch\\([^)]*\\))`))?.[1];

describe('global focus ring', () => {
  it('has no outline:none left except the pointer-modality text-field rule and .paper-open', () => {
    expect(css.match(/outline:\s*(none|0)\b/g)?.length).toBe(2);
  });

  it('the selected sticky swatch still shows the focus ring (its is-on outline outranks the global rule)', () => {
    expect(css).toMatch(/\.sticky-swatch\.is-on:focus-visible\s*\{\s*outline:\s*2px solid var\(--focus-ring\);\s*outline-offset:\s*2px;/);
  });

  it('no component sets inline outline none or the outline-none class', () => {
    expect(Object.keys(tsx).length).toBeGreaterThan(10);
    for (const [path, src] of Object.entries(tsx)) {
      expect(src, path).not.toMatch(/outline:\s*['"]none['"]|\boutline-none\b/);
    }
  });

  it('--focus-ring has >= 3:1 contrast against --bg, --bg-2, --bg-3 in :root and .dark', () => {
    for (const sel of [':root', '.dark']) {
      const body = block(sel);
      const ring = variable(body, '--focus-ring');
      expect(ring, `${sel} --focus-ring`).toBeDefined();
      for (const bg of ['--bg', '--bg-2', '--bg-3']) {
        const colour = variable(body, `${bg}`);
        expect(colour, `${sel} ${bg}`).toBeDefined();
        expect(contrast(ring!, colour!), `${sel} ${bg}`).toBeGreaterThanOrEqual(3);
      }
    }
  });

  it('every descendant revealed on :hover is also revealed on :focus-within', () => {
    const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '');
    const rules = [...stripped.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({
      selectors: m[1].split(',').map((s) => s.trim()),
      body: m[2],
    }));
    const all = new Set(rules.flatMap((r) => r.selectors));
    const missing: string[] = [];
    for (const r of rules) {
      if (!/opacity:\s*1\b|visibility:\s*visible/.test(r.body)) continue;
      for (const sel of r.selectors) {
        const m = sel.match(/^(.+?):hover(\s+.+)$/);
        if (!m) continue;
        const twin = `${m[1]}:focus-within${m[2]}`;
        if (!all.has(twin)) missing.push(sel);
      }
    }
    expect(missing).toEqual([]);
  });

  it('draws the chat-list row ring inside its scroller, which would clip an outer ring', () => {
    expect(css).toMatch(/\.chat-convs-row:focus-visible\s*\{[^}]*outline-offset:\s*-2px/);
  });

  it('draws the book divider ring inside its box, which fills the height of an overflow-hidden screen', () => {
    expect(css).toMatch(/div\[role="separator"\]:focus-visible\s*\{[^}]*outline-offset:\s*-2px/);
  });

  it('gives the scrolling header button groups room for the ring, which overflow-x:auto would clip', () => {
    expect(css).toMatch(/\.hdr-scroll\s*\{[^}]*padding:\s*5px[^}]*margin-block:\s*-5px/);
  });
});
