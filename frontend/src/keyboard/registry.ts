import { catalogEntry, type LayerScope, type Scope, type ScreenScope, type ShortcutId } from './catalog';
import { isTypingTarget } from './dom';

/** Return false for "not handled, keep looking". Anything else counts as handled. */
export type ShortcutHandler = (e: KeyboardEvent) => boolean | void;

interface Registration { id: ShortcutId; scope: Scope; key: string; handler: ShortcutHandler }
interface Layer { onEscape: () => void; scope?: LayerScope }

let registrations: Registration[] = [];
let layers: Layer[] = [];
let screen: ScreenScope | null = null;
let held = new Set<string>();
let version = 0;
let subscribers = new Set<() => void>();
let installed = false;

function changed() {
  version += 1;
  subscribers.forEach((fn) => fn());
}

/**
 * The key a shortcut should see. On a non-Latin layout `key` is not an ASCII
 * letter (a single Arabic letter, a two-character ligature, or Unidentified),
 * so use the physical letter from `code`. Named keys (Dead, Escape, arrows...)
 * keep their own meaning.
 */
export function normalizeKey(e: { key: string; code?: string }): string {
  if (e.key === '؟') return '?';
  if (e.key === 'Unidentified' || /[^\x00-\x7f]/.test(e.key)) {
    const m = /^Key([A-Z])$/.exec(e.code ?? '');
    if (m) return m[1].toLowerCase();
  }
  return e.key;
}

const isLetter = (k: string) => /^[a-zA-Z]$/.test(k);

function onKeyup(e: KeyboardEvent) {
  held.delete(normalizeKey(e).toLowerCase());
}

function onBlur() {
  held.clear();
}

function install() {
  if (installed) return;
  installed = true;
  window.addEventListener('keydown', handleKeydown);
  window.addEventListener('keyup', onKeyup);
  window.addEventListener('blur', onBlur);
}

export function handleKeydown(e: KeyboardEvent): void {
  if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  const k = normalizeKey(e);
  const typing = isTypingTarget(e.target);
  if (isLetter(k) && !typing) held.add(k.toLowerCase());
  if (typing && k !== 'Escape') return;

  let scopes: Scope[];
  const top = layers[layers.length - 1];
  if (top) {
    if (k === 'Escape') {
      e.preventDefault();
      top.onEscape();
      return;
    }
    scopes = top.scope ? [top.scope] : [];
  } else {
    scopes = screen ? [screen, 'global'] : ['global'];
  }

  for (const scope of scopes) {
    for (let i = registrations.length - 1; i >= 0; i--) {
      const r = registrations[i];
      if (r.scope !== scope) continue;
      const plus = r.key.indexOf('+');
      const matches = plus > 0 && r.key.length > 1
        ? r.key.slice(plus + 1) === k && held.has(r.key.slice(0, plus))
        : r.key === k;
      if (!matches) continue;
      if (r.handler(e) !== false) {
        e.preventDefault();
        return;
      }
    }
  }
}

export function registerShortcut(id: ShortcutId, handler: ShortcutHandler): () => void {
  const entry = catalogEntry(id);
  if (!entry || entry.kind !== 'shortcut' || !entry.key) throw new Error(`Unknown shortcut: ${id}`);
  install();
  const reg: Registration = { id, scope: entry.scope, key: entry.key, handler };
  registrations.push(reg);
  changed();
  return () => {
    const i = registrations.indexOf(reg);
    if (i < 0) return;
    registrations.splice(i, 1);
    changed();
  };
}

export function pushLayer(layer: { onEscape: () => void; scope?: LayerScope }): () => void {
  install();
  const entry: Layer = { onEscape: layer.onEscape, scope: layer.scope };
  layers.push(entry);
  changed();
  return () => {
    const i = layers.indexOf(entry);
    if (i < 0) return;
    layers.splice(i, 1);
    changed();
  };
}

export function setScreen(scope: ScreenScope): () => void {
  install();
  screen = scope;
  changed();
  return () => {
    if (screen !== scope) return;
    screen = null;
    changed();
  };
}

export function getScreen(): ScreenScope | null {
  return screen;
}

export function registeredIds(scope: Scope): ShortcutId[] {
  return registrations.filter((r) => r.scope === scope).map((r) => r.id);
}

export function layerDepth(): number {
  return layers.length;
}

export function subscribe(fn: () => void): () => void {
  subscribers.add(fn);
  return () => {
    subscribers.delete(fn);
  };
}

export function getVersion(): number {
  return version;
}

/** Tests only: return the module to its freshly loaded state. */
export function __resetRegistry(): void {
  if (installed) {
    window.removeEventListener('keydown', handleKeydown);
    window.removeEventListener('keyup', onKeyup);
    window.removeEventListener('blur', onBlur);
    installed = false;
  }
  registrations = [];
  layers = [];
  screen = null;
  held = new Set();
  subscribers = new Set();
  version = 0;
}
