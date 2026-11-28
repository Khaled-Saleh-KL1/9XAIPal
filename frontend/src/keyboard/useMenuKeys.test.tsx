import { useRef, useState } from 'react';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { __resetRegistry, registerShortcut } from './registry';
import { useMenuKeys } from './useMenuKeys';

function Harness() {
  const [open, setOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const onKeyDown = useMenuKeys({ open, menuRef, triggerRef, close: () => setOpen(false) });
  return (
    <>
      <button ref={triggerRef} onClick={() => setOpen((v) => !v)}>trigger</button>
      {open && (
        <div ref={menuRef} role="menu" onKeyDown={onKeyDown}>
          <button role="menuitem">one</button>
          <button role="menuitem" onClick={() => setOpen(false)}>two</button>
          <button role="menuitem">three</button>
        </div>
      )}
    </>
  );
}

async function openMenu() {
  const user = userEvent.setup();
  render(<Harness />);
  await user.click(screen.getByText('trigger'));
  await act(async () => { await new Promise((r) => requestAnimationFrame(() => r(null))); });
  return user;
}

afterEach(() => __resetRegistry());

describe('useMenuKeys', () => {
  it('opening focuses the first item', async () => {
    await openMenu();
    expect(screen.getByText('one')).toHaveFocus();
  });

  it('ArrowDown/ArrowUp move with wrap; Home/End jump', async () => {
    const user = await openMenu();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByText('two')).toHaveFocus();
    await user.keyboard('{ArrowDown}{ArrowDown}');
    expect(screen.getByText('one')).toHaveFocus();
    await user.keyboard('{ArrowUp}');
    expect(screen.getByText('three')).toHaveFocus();
    await user.keyboard('{Home}');
    expect(screen.getByText('one')).toHaveFocus();
    await user.keyboard('{End}');
    expect(screen.getByText('three')).toHaveFocus();
  });

  it('Escape closes and returns focus to the trigger', async () => {
    const user = await openMenu();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(screen.getByText('trigger')).toHaveFocus();
  });

  it('Tab closes the menu and returns focus to the trigger', async () => {
    const user = await openMenu();
    await user.keyboard('{Tab}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(screen.getByText('trigger')).toHaveFocus();
  });

  it('choosing an item closes the menu and focus returns to the trigger, not body', async () => {
    const user = await openMenu();
    await user.keyboard('{ArrowDown}{Enter}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(screen.getByText('trigger')).toHaveFocus();
  });

  it('choosing an item whose action moved focus elsewhere leaves focus there', async () => {
    const user = await openMenu();
    const elsewhere = document.createElement('button');
    document.body.appendChild(elsewhere);
    screen.getByText('two').addEventListener('click', () => elsewhere.focus());
    await user.keyboard('{ArrowDown}{Enter}');
    expect(elsewhere).toHaveFocus();
    elsewhere.remove();
  });

  it('the guide shortcut ? is suppressed while the menu is open', async () => {
    const guide = vi.fn();
    registerShortcut('global.guide', guide);
    const user = await openMenu();
    await user.keyboard('?');
    expect(guide).not.toHaveBeenCalled();
  });
});
