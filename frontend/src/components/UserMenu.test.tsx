import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const { logout } = vi.hoisted(() => ({ logout: vi.fn() }));
vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'u', email: 'a@b.co', display_name: 'Khaled' }, logout }),
}));

import { UserMenuInline } from './UserMenu';
import { __resetRegistry } from '../keyboard/registry';

afterEach(() => __resetRegistry());

beforeEach(() => {
  logout.mockReset();
  window.history.replaceState(null, '', '#/library');
});

it('opens the About page from the user menu', async () => {
  render(<UserMenuInline />);
  await userEvent.click(screen.getByRole('button', { name: 'Khaled' }));
  await userEvent.click(screen.getByRole('menuitem', { name: 'About 9XAIPal' }));
  expect(window.location.hash).toBe('#/welcome');
  expect(screen.queryByRole('menu')).toBeNull();
});

it('keyboard: Enter on the avatar opens the menu with "About 9XAIPal" focused; ArrowDown focuses Sign out; Escape returns to the avatar', async () => {
  const user = userEvent.setup();
  render(<UserMenuInline />);
  const avatar = screen.getByRole('button', { name: 'Khaled' });
  avatar.focus();
  await user.keyboard('{Enter}');
  await act(async () => { await new Promise((r) => requestAnimationFrame(() => r(null))); });
  expect(screen.getByRole('menuitem', { name: 'About 9XAIPal' })).toHaveFocus();
  await user.keyboard('{ArrowDown}');
  expect(screen.getByRole('menuitem', { name: 'Use white paper' })).toHaveFocus();
  await user.keyboard('{ArrowDown}');
  expect(screen.getByRole('menuitem', { name: 'Sign out' })).toHaveFocus();
  await user.keyboard('{Escape}');
  expect(avatar).toHaveFocus();
});

it('switches the paper between sand and white and remembers it', async () => {
  render(<UserMenuInline />);
  await userEvent.click(screen.getByRole('button', { name: 'Khaled' }));
  await userEvent.click(screen.getByRole('menuitem', { name: 'Use white paper' }));
  expect(document.documentElement.dataset.paper).toBe('white');
  expect(localStorage.getItem('9xaipal-paper')).toBe('white');
  await userEvent.click(screen.getByRole('button', { name: 'Khaled' }));
  await userEvent.click(screen.getByRole('menuitem', { name: 'Use sand paper' }));
  expect(document.documentElement.dataset.paper).toBeUndefined();
});
