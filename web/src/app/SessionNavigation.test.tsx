import { testAttachmentPolicy } from '../test/attachmentPolicy';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import * as client from '../api/client';
import { api } from '../api/client';
import { sessionHistory, switchResponse } from '../test/sessionHistory';

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each(['confirmed', 'failed', 'superseded'] as const)(
  'keeps a send with its previewed destination when binding is %s', async outcome => {
    const row = (id: string) => ({ id, title: id, messages: 1, started_at: '', updated_at: '', current: false });
    vi.spyOn(api, 'listSessions').mockResolvedValue({ items: ['a', 'b', 'c'].map(row) });
    vi.spyOn(api, 'health').mockResolvedValue({ provider: 'test', model: 'model', status: 'ok',
      version: 'test', busy: false, attachment_policy: testAttachmentPolicy, static_ready: true, active_turn_id: null });
    vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
    const history = vi.spyOn(api, 'history').mockImplementation(async id => sessionHistory(id, 'History ' + id));
    const turn = { session_id: 'a', turn_id: 1, text: 'Running in A' };
    let bound = 'a';
    vi.spyOn(client, 'queueState').mockImplementation(async () => ({ session_id: bound, revision: 0,
      waiting: [], paused: false, active: bound === 'a' ? turn : null }));
    vi.spyOn(client, 'replayTurn').mockImplementation(async (_id, _seq, _emit, signal) => {
      if (!signal?.aborted) await new Promise<void>(resolve => signal?.addEventListener('abort', () => resolve()));
    });
    const cancel = vi.spyOn(api, 'cancelTurn');
    let finish!: () => void;
    const hold = new Promise<void>(resolve => { finish = resolve; });
    let pending = true;
    vi.spyOn(api, 'switchSession').mockImplementation(async id => {
      if (id === 'b' && pending) {
        await hold;
        pending = false;
        if (outcome === 'failed') throw new client.ApiError('Could not switch', 'denied', 409);
      }
      bound = id;
      return switchResponse(sessionHistory(id, 'History ' + id));
    });
    const submit = vi.spyOn(client, 'submitChat').mockResolvedValue({ session_id: 'b', turn_id: 2,
      text: 'B draft', history_only: true });
    const input = () => screen.getByRole('textbox', { name: 'Message' }) as HTMLTextAreaElement;
    const click = async (id: string) => fireEvent.click(await screen.findByTestId('session-' + id));
    render(<App />);
    await click('a');
    await screen.findByRole('button', { name: 'Stop' });
    await click('b');
    expect(screen.getByTestId('session-b').getAttribute('aria-current')).toBe('page');
    expect(screen.queryByText('Loading conversation…')).toBeNull();
    expect(history).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(cancel).not.toHaveBeenCalled();
    const file = new File(['test'], 'b.txt');
    fireEvent.change(input(), { target: { value: 'B draft' } });
    fireEvent.change(screen.getByLabelText('Select attachments'), { target: { files: [file] } });
    // 等待切换期间，文本框仍支持原生换行。
    expect(fireEvent.keyDown(input(), { key: 'Enter', shiftKey: true })).toBe(true);
    expect(input().readOnly).toBe(false);
    fireEvent.keyDown(input(), { key: 'Enter' });
    fireEvent.keyDown(input(), { key: 'Enter' });
    expect(screen.getByText('Waiting to send…')).toBeTruthy();
    expect(submit).not.toHaveBeenCalled();
    if (outcome === 'superseded') await click('c');
    await act(async () => { finish(); });
    if (outcome === 'confirmed') {
      await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
      expect(submit.mock.calls[0][0]).toMatchObject({ session_id: 'b', message: 'B draft' });
      expect(submit.mock.calls[0][1]).toEqual([file]);
      expect(input().value).toBe('');
    } else {
      await screen.findByText(outcome === 'failed' ? 'Could not switch' : 'History c');
      expect(input().value).toBe('');
      await click('b');
      await waitFor(() => expect(input().value).toBe('B draft'));
      expect(screen.getByRole('button', { name: 'Remove b.txt' })).toBeTruthy();
      expect(submit).not.toHaveBeenCalled();
    }
  },
);

it('assigns the original blank draft to a late first receipt and keeps the next blank draft separate', async () => {
  const origin = { id: 'a', title: 'First', messages: 1, started_at: '', updated_at: '', current: false };
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [origin] });
  vi.spyOn(api, 'health').mockResolvedValue({ provider: 'test', model: 'model', status: 'ok',
    version: 'test', busy: false, attachment_policy: testAttachmentPolicy, static_ready: true, active_turn_id: null });
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'queueState').mockResolvedValue({ session_id: null, revision: 0, waiting: [], paused: false, active: null });
  vi.spyOn(api, 'history').mockResolvedValue({ session_id: 'a', title: 'First', current: true, summary: null, has_earlier: false, items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a')));
  const create = vi.spyOn(api, 'createSession').mockResolvedValue({ session_id: null, title: '' });
  let receipt!: (value: client.TurnReceipt) => void;
  const submit = vi.spyOn(client, 'submitChat').mockReturnValue(new Promise(resolve => { receipt = resolve; }));
  const input = () => screen.getByRole('textbox', { name: 'Message' }) as HTMLTextAreaElement;
  render(<App />);
  await screen.findByTestId('session-a');
  fireEvent.change(input(), { target: { value: 'First question' } });
  fireEvent.keyDown(input(), { key: 'Enter' });
  await waitFor(() => expect(submit).toHaveBeenCalledOnce());
  fireEvent.change(input(), { target: { value: 'Draft for the original chat' } });
  fireEvent.click(screen.getByRole('button', { name: 'New chat' }));
  expect(input().value).toBe('');
  fireEvent.change(input(), { target: { value: 'Draft for the next chat' } });
  fireEvent.keyDown(input(), { key: 'Enter' });
  expect(create).not.toHaveBeenCalled();
  await act(async () => { receipt({ session_id: 'a', turn_id: 1, text: 'First question' }); });
  await waitFor(() => expect(create).toHaveBeenCalledOnce());
  expect(input().value).toBe('Draft for the next chat');
  fireEvent.click(screen.getByTestId('session-a'));
  await waitFor(() => expect(input().value).toBe('Draft for the original chat'));
  fireEvent.click(screen.getByRole('button', { name: 'New chat' }));
  await waitFor(() => expect(input().value).toBe('Draft for the next chat'));
  expect(submit).toHaveBeenCalledOnce();
});

