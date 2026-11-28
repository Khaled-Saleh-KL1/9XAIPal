import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { ConfirmProvider, useConfirm } from './ConfirmDialog';
import { MotionRoot } from '../motion';

let result: Promise<boolean> | null = null;

function Opener() {
  const confirm = useConfirm();
  return <button type="button" onClick={() => { result = confirm({ title: 'Delete?', confirmLabel: 'Delete', tone: 'danger' }); }}>Open</button>;
}

async function openDialog() {
  const user = userEvent.setup();
  render(<MotionRoot><ConfirmProvider><Opener /></ConfirmProvider></MotionRoot>);
  await user.click(screen.getByRole('button', { name: 'Open' }));
  await screen.findByRole('dialog');
  return user;
}

describe('ConfirmDialog keyboard', () => {
  it('Enter on Cancel cancels and does not confirm', async () => {
    const user = await openDialog();
    screen.getByRole('button', { name: 'Cancel' }).focus();
    await user.keyboard('{Enter}');
    await expect(result).resolves.toBe(false);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('Enter on Confirm confirms', async () => {
    const user = await openDialog();
    expect(screen.getByRole('button', { name: 'Delete' })).toHaveFocus();
    await user.keyboard('{Enter}');
    await expect(result).resolves.toBe(true);
  });

  it('Enter on the card itself still confirms', async () => {
    const user = await openDialog();
    (document.querySelector('.confirm-title') as HTMLElement).setAttribute('tabindex', '-1');
    (document.querySelector('.confirm-title') as HTMLElement).focus();
    await user.keyboard('{Enter}');
    await expect(result).resolves.toBe(true);
  });
});
