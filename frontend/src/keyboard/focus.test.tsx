import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppProviders } from '../AppProviders';
import { __resetFocus, focusAfterRemoval, focusMain, neighbourFor, registerMainRegion, requestRouteFocus } from './focus';
import { restoreFocus } from '../motion/useFocusTrap';
import { __resetRegistry } from './registry';
import { useScreenRegion } from './hooks';
import { useRef, useState } from 'react';

afterEach(() => {
  __resetFocus();
  __resetRegistry();
  document.body.innerHTML = '';
});

function makeRegion(): HTMLElement {
  const el = document.createElement('div');
  el.tabIndex = -1;
  document.body.appendChild(el);
  return el;
}

describe('focus regions', () => {
  it('focusMain focuses the latest registered region', () => {
    const a = makeRegion();
    const b = makeRegion();
    registerMainRegion(a);
    registerMainRegion(b);
    expect(focusMain()).toBe(true);
    expect(document.activeElement).toBe(b);
    expect(b.hasAttribute('data-screen-region')).toBe(true);
  });

  it('focusMain returns false with no region', () => {
    expect(focusMain()).toBe(false);
  });

  it('a route request focuses the region present on the next frame', async () => {
    const a = makeRegion();
    const b = makeRegion();
    const offA = registerMainRegion(a);
    requestRouteFocus();
    offA();
    registerMainRegion(b);
    await waitFor(() => expect(document.activeElement).toBe(b));
  });

  it('a request made while no region exists is kept until one registers', async () => {
    // React can run the incoming screen's passive effect after the frame in which the
    // outgoing screen's focus handoff was requested.
    requestRouteFocus();
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    const late = makeRegion();
    registerMainRegion(late);
    await waitFor(() => expect(document.activeElement).toBe(late));
  });

  it('registering without a request does not move focus', async () => {
    const a = makeRegion();
    registerMainRegion(a);
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    expect(document.activeElement).not.toBe(a);
  });

  it('a focused placeholder hands focus to the region that replaces it', async () => {
    const p = makeRegion();
    const off = registerMainRegion(p, { placeholder: true });
    p.focus();
    off();
    const real = makeRegion();
    registerMainRegion(real);
    await waitFor(() => expect(document.activeElement).toBe(real));
  });

  it('an unfocused placeholder does not hand off', async () => {
    const p = makeRegion();
    const off = registerMainRegion(p, { placeholder: true });
    off();
    const real = makeRegion();
    registerMainRegion(real);
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    expect(document.activeElement).not.toBe(real);
  });

  it('neighbourFor returns the next match, else the previous, else null', () => {
    document.body.innerHTML = '<ul><li class="i" id="a"></li><li class="i" id="b"></li><li class="i" id="c"></li></ul>';
    const $ = (id: string) => document.getElementById(id)!;
    expect(neighbourFor($('a'), '.i')).toBe($('b'));
    expect(neighbourFor($('b'), '.i')).toBe($('c'));
    expect(neighbourFor($('c'), '.i')).toBe($('b'));
    document.body.innerHTML = '<ul><li class="i" id="a"></li></ul>';
    expect(neighbourFor($('a'), '.i')).toBeNull();
  });

  it('SkipLink is the first Tab stop and moves focus to the main region', async () => {
    function Stub() {
      const ref = useRef<HTMLElement>(null);
      useScreenRegion('library', ref);
      return <main ref={ref} tabIndex={-1}><button>inside</button></main>;
    }
    render(<AppProviders><Stub /></AppProviders>);
    await userEvent.tab();
    const skip = screen.getByRole('button', { name: 'Skip to content' });
    expect(document.activeElement).toBe(skip);
    await userEvent.keyboard('{Enter}');
    expect(document.activeElement).toBe(document.querySelector('main'));
  });

  it('a focused placeholder hands focus over through a real React unmount', async () => {
    let swap: () => void = () => {};
    function Opening() {
      const ref = useRef<HTMLDivElement>(null);
      useScreenRegion('reader', ref, { placeholder: true });
      return <div ref={ref} tabIndex={-1} data-testid="opening" />;
    }
    function Real() {
      const ref = useRef<HTMLDivElement>(null);
      useScreenRegion('reader', ref);
      return <div ref={ref} tabIndex={0} data-testid="real" />;
    }
    function Host() {
      const [ready, setReady] = useState(false);
      swap = () => setReady(true);
      return ready ? <Real /> : <Opening />;
    }
    render(<Host />);
    screen.getByTestId('opening').focus();
    expect(document.activeElement).toBe(screen.getByTestId('opening'));
    act(() => swap());
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('real')));
  });

  it('a focused screen region that unmounts hands focus to the region that replaces it', async () => {
    // The route-focus request can land on the outgoing screen (still mounted while it
    // animates out) before the incoming one exists; its unmount must not strand focus.
    let swap: () => void = () => {};
    function Outgoing() {
      const ref = useRef<HTMLDivElement>(null);
      useScreenRegion('library', ref);
      return <div ref={ref} tabIndex={-1} data-testid="outgoing" />;
    }
    function Incoming() {
      const ref = useRef<HTMLDivElement>(null);
      useScreenRegion('reader', ref);
      return <div ref={ref} tabIndex={0} data-testid="incoming" />;
    }
    function Host() {
      const [next, setNext] = useState(false);
      swap = () => setNext(true);
      return next ? <Incoming /> : <Outgoing />;
    }
    render(<Host />);
    screen.getByTestId('outgoing').focus();
    act(() => swap());
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('incoming')));
  });
});

describe('focusAfterRemoval scrolling', () => {
  async function removeFirst(modality?: string) {
    if (modality) document.documentElement.dataset.modality = modality;
    else delete document.documentElement.dataset.modality;
    document.body.innerHTML = '<div class="it"><button id="a">a</button></div><div class="it"><button id="b">b</button></div>';
    const a = document.getElementById('a')!;
    const b = document.getElementById('b')!;
    const spy = vi.spyOn(b, 'focus');
    const restore = focusAfterRemoval(a, '.it');
    a.closest('.it')!.remove();
    restore();
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    expect(spy).toHaveBeenCalledTimes(1);
    return spy.mock.calls[0][0];
  }
  afterEach(() => { delete document.documentElement.dataset.modality; document.body.innerHTML = ''; });

  it('does not scroll when the user is on mouse or touch', async () => {
    expect(await removeFirst('pointer')).toEqual({ preventScroll: true });
  });
  it('does not scroll when modality is unknown', async () => {
    expect(await removeFirst()).toEqual({ preventScroll: true });
  });
  it('scrolls the next item into view for keyboard users', async () => {
    expect(await removeFirst('keyboard')).toBeUndefined();
  });
});

describe('restoreFocus', () => {
  afterEach(() => { delete document.documentElement.dataset.modality; document.body.innerHTML = ''; __resetFocus(); });
  it.each([['pointer', { preventScroll: true }], ['keyboard', undefined]])('focuses the opener for %s modality', (m, expected) => {
    document.documentElement.dataset.modality = m;
    document.body.innerHTML = '<button id="o">o</button>';
    const o = document.getElementById('o')!;
    const spy = vi.spyOn(o, 'focus');
    restoreFocus(o);
    expect(spy).toHaveBeenCalledWith(expected);
  });
  it('falls back to the main region when the opener is gone', () => {
    document.body.innerHTML = '<main id="m" tabindex="-1"></main><button id="o">o</button>';
    registerMainRegion(document.getElementById('m')!);
    const o = document.getElementById('o')!;
    o.remove();
    restoreFocus(o);
    expect(document.activeElement).toBe(document.getElementById('m'));
  });
});
