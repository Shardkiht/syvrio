import { testAttachmentPolicy } from '../../test/attachmentPolicy';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setLanguage } from '../../shared/i18n';
import { TooltipLayer } from '../../shared/TooltipLayer';
import { SettingsPanel } from './SettingsPanel';
import { api } from '../../api/client';
import { SHORTCUT_HELP } from '../../shared/shortcuts';
import type { ActionResponse, CommandResponse, ModelSearchResponse } from '../../types';

const HEALTH = {
  status: 'ok', version: '0.4.0.dev0', provider: 'deepseek', model: 'deepseek-flash',
  busy: false, active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
};

function json(payload: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => payload } as unknown as Response;
}

const commandResult = (patch: Partial<CommandResponse>): CommandResponse => ({
  status: 'ok', command: '', intent: '', message: 'ok', data: null,
  session_id: null, refresh_sessions: false, refresh_history: false, ...patch,
});

/** 提供四个只读命令及供应商操作，并记录每一条命令。 */
function installFetch(initialBudget = 100000) {
  const lines: string[] = [];
  let shortcutOverrides: Record<string, string> = {};
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (url === '/api/settings/shortcuts') {
      if (method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { overrides?: Record<string, string> };
        shortcutOverrides = body.overrides ?? {};
      }
      return json({ overrides: shortcutOverrides });
    }
    if (url.startsWith('/api/settings/models?')) {
      const params = new URLSearchParams(url.split('?')[1]);
      const query = params.get('q') ?? '';
      lines.push((params.get('refresh') === 'true' ? 'refresh:' : 'search:') + query);
      const rows = [
        { provider: 'deepseek', model: 'deepseek-flash', label: 'deepseek/deepseek-flash', current: true },
        { provider: 'deepseek', model: 'deepseek-pro', label: 'deepseek/deepseek-pro', current: false },
      ];
      rows.push({ provider: 'other', model: 'distant', label: 'Distant', current: false });
      if (params.get('include_all') === 'true') {
        rows.push({ provider: 'other', model: 'specialized', label: 'Specialized', current: false });
      }
      const kind = params.get('model_type');
      return json({ items: rows.filter(row =>
        row.label.toLowerCase().includes(query.toLowerCase())
        && (!kind || (row.model === 'specialized' ? 'embedding' : 'chat') === kind)
      ), unavailable_providers: [] });
    }
    if (url === '/api/settings/providers') {
      return json({ items: [
        { key: 'deepseek', label: 'DeepSeek', configured: true, current: true, can_remove_key: false, endpoint: 'https://api.deepseek.com' },
      ] });
    }
    if (url === '/api/settings/providers/deepseek') {
      return json({ ok: true, message: 'Key saved.', refresh_health: true });
    }
    if (url.startsWith('/api/usage/llm')) {
      return json({
        range: 'month',
        total: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, requests: 2 },
        by_provider: [],
        by_model: [],
        by_source: [],
      });
    }
    if (url === '/api/commands' && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as { line: string };
      lines.push(body.line);
      if (body.line === '/think') {
        return json(commandResult({
          command: 'think', data: { current: 'high', options: ['auto', '', 'low', 'medium', 'high'] },
        }));
      }
      if (body.line === '/context') {
        return json(commandResult({
          command: 'context', data: { current: initialBudget, options: [100000, 200000, 400000, 600000] },
        }));
      }
      return json(commandResult({ command: 'model', intent: 'model', message: `applied ${body.line}` }));
    }
    return json({ error: { code: 'not_found', message: 'Not found' } }, 404);
  });
  return lines;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); setLanguage('en'); localStorage.removeItem('syvrio.language'); });

describe('settings panel', () => {
  it('searches and refreshes the filtered catalog without submitting typed model IDs', async () => {
    const lines = installFetch();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('model-deepseek-deepseek-pro');
    const search = screen.getByRole('searchbox', { name: 'Search models by name' });
    const refresh = screen.getByRole('button', { name: 'Refresh model list' });
    expect(refresh.title).toBe('');
    expect(search.compareDocumentPosition(refresh) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText('Switch by model ID')).toBeNull();
    expect(within(screen.getByTestId('settings-models')).queryByRole('button', { name: 'Apply' })).toBeNull();
    fireEvent.change(search, { target: { value: '  PRO  ' } });
    expect(screen.queryByTestId('model-deepseek-deepseek-flash')).toBeNull();
    expect(await screen.findByTestId('model-deepseek-deepseek-pro')).toBeTruthy();
    expect(lines.filter(line => line.startsWith('search:'))).toEqual(['search:']);
    fireEvent.click(refresh);
    await waitFor(() => expect(lines).toContain('refresh:'));
    expect((search as HTMLInputElement).value).toBe('  PRO  ');
    fireEvent.change(search, { target: { value: 'distant' } });
    expect(await screen.findByTestId('model-other-distant')).toBeTruthy();
    fireEvent.change(search, { target: { value: 'unknown-model' } });
    fireEvent.keyDown(search, { key: 'Enter' });
    expect(await screen.findByText('No matching models.')).toBeTruthy();
    expect(lines.filter(line => line.startsWith('/model '))).toEqual([]);
    fireEvent.change(search, { target: { value: '' } });
    fireEvent.click(await screen.findByTestId('model-deepseek-deepseek-pro'));
    await waitFor(() => expect(lines).toContain('/model deepseek/deepseek-pro'));
  });

  it('reveals all models without clearing the search and allows selecting a hidden model', async () => {
    const lines = installFetch();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('model-deepseek-deepseek-pro');
    const search = screen.getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'specialized' } });
    expect(await screen.findByText('No matching models.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Show all models' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Specialized' }));
    await waitFor(() => expect(lines).toContain('/model other/specialized'));
    expect((search as HTMLInputElement).value).toBe('specialized');

    fireEvent.click(screen.getByRole('button', { name: 'Show chat models' }));
    expect(await screen.findByText('No matching models.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Specialized' })).toBeNull();
    expect(lines.some(line => line.startsWith('refresh:'))).toBe(false);
  });

  it('filters the catalog by model type with keyboard navigation and focus restore', async () => {
    installFetch();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('model-deepseek-deepseek-pro');
    const type = screen.getByRole('button', { name: 'Model type' });
    expect(screen.queryByRole('menu')).toBeNull();
    fireEvent.click(type);
    const clear = screen.getByRole('menuitemradio', { name: 'All types' });
    expect(clear.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(clear);
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Embedding' }));
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(type);
    expect(await screen.findByTestId('model-other-specialized')).toBeTruthy();
    expect(screen.queryByTestId('model-deepseek-deepseek-pro')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Show chat models' }));
    fireEvent.keyDown(type, { key: 'ArrowDown' });
    const active = screen.getByRole('menuitemradio', { name: 'All types' });
    fireEvent.keyDown(active, { key: 'ArrowDown' });
    const next = screen.getByRole('menuitemradio', { name: 'Chat' });
    expect(document.activeElement).toBe(next);
    fireEvent.keyDown(next, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(type);
    expect(await screen.findByTestId('model-deepseek-deepseek-pro')).toBeTruthy();
    expect(screen.queryByTestId('model-other-specialized')).toBeNull();
  });

  it('keeps the model type menu open when a blur has no related target', async () => {
    installFetch();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByRole('button', { name: 'Model type' }));
    const option = screen.getByRole('menuitemradio', { name: 'All types' });
    fireEvent.blur(option, { relatedTarget: null });
    expect(screen.getByRole('menu')).toBeTruthy();
    fireEvent.blur(option, { relatedTarget: document.body });
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('lists models and switches through /model during a reply', async () => {
    const lines = installFetch();
    const onChanged = vi.fn();
    render(
      <SettingsPanel health={{ ...HEALTH, busy: true }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={onChanged} />,
    );

    await waitFor(() => expect(screen.getByTestId('settings-models').textContent).toContain('deepseek-pro'));

    expect(screen.getByRole('button', { name: 'deepseek/deepseek-flash', pressed: true })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'deepseek/deepseek-pro', pressed: false }));
    await waitFor(() => expect(lines).toContain('/model deepseek/deepseek-pro'));
    expect(await screen.findByText('applied /model deepseek/deepseek-pro')).toBeTruthy();
    expect(onChanged).toHaveBeenCalled();
  });

  it('shows reasoning options and applies one during a reply', async () => {
    const lines = installFetch();
    render(
      <SettingsPanel health={{ ...HEALTH, busy: true }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );
    await screen.findByTestId('think-auto');
    expect(screen.getByText('“default” uses the provider setting.')).toBeTruthy();
    const options = within(screen.getByRole('group', { name: 'Reasoning effort' })).getAllByRole('button');
    expect(options.map(button => button.textContent))
      .toEqual(['auto', 'default', 'low', 'medium', 'high']);
    expect(screen.getByTestId('think-high').getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(screen.getByTestId('think-high'));
    await waitFor(() => expect(lines).toContain('/think high'));
  });

  it('applies a context window choice during a reply', async () => {
    const lines = installFetch();
    render(
      <SettingsPanel health={{ ...HEALTH, busy: true }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );
    const current = await screen.findByRole('button', { name: '100,000 tokens', pressed: true });
    expect(current.textContent).toBe('100k');
    fireEvent.click(screen.getByRole('button', { name: '200,000 tokens', pressed: false }));
    await waitFor(() => expect(lines).toContain('/context 200000'));
  });

  it('submits a custom budget as an integer token count', async () => {
    const lines = installFetch(55000);
    render(
      <SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}}
        onChanged={() => {}} initialSection="context" />,
    );
    const input = screen.getByRole('spinbutton', { name: 'Custom budget' });
    expect(await screen.findByText('Current: 55,000 tokens')).toBeTruthy();
    expect(within(screen.getByRole('group', { name: 'Context window presets' })).queryByRole('button', { pressed: true })).toBeNull();
    const apply = screen.getByRole('button', { name: 'Apply' }) as HTMLButtonElement;
    fireEvent.change(input, { target: { value: '49999' } });
    expect(apply.disabled).toBe(true);
    fireEvent.change(input, { target: { value: '50000' } });
    expect(apply.disabled).toBe(false);
    fireEvent.change(input, { target: { value: '275000' } });
    expect(apply.disabled).toBe(false);
    fireEvent.click(apply);
    expect(lines).not.toContain('/context 275000');
    expect(screen.getByText('Set context window to 275,000 tokens?')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(lines).toContain('/context 275000'));
  });

  it('reserves a check slot on every choice and keeps the custom context note in the header row', async () => {
    installFetch(55000);
    render(
      <SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}}
        onChanged={() => {}} initialSection="context" />,
    );
    const note = await screen.findByText('Current: 55,000 tokens');
    await screen.findByTestId('think-high');
    await screen.findByTestId('model-deepseek-deepseek-pro');
    // 自定义上下文值并入标题行，不再在选项行下方额外插一行推挤模型列表。
    const contextRow = screen.getByTestId('settings-context');
    expect(note.closest('.model-control-head')).toBeTruthy();
    expect(contextRow.lastElementChild!.classList.contains('model-context-inline')).toBe(true);
    // 未选中项保留与选中态同宽的勾选占位，切换选项时相邻按钮 0px 横移。
    const thinkButtons = within(screen.getByRole('group', { name: 'Reasoning effort' })).getAllByRole('button');
    expect(thinkButtons.length).toBeGreaterThan(1);
    expect(thinkButtons.every(button => button.querySelector('svg.choice-check'))).toBe(true);
    expect(thinkButtons.filter(button => !button.querySelector('.choice-check-idle'))).toHaveLength(1);
    const modelButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('.model-choice'));
    expect(modelButtons.length).toBeGreaterThan(1);
    expect(modelButtons.every(button => button.querySelector('svg.choice-check'))).toBe(true);
    expect(modelButtons.filter(button => !button.querySelector('.choice-check-idle'))).toHaveLength(1);
  });

  it('reuses provider management under the providers tab', async () => {
    installFetch();
    render(
      <SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );
    fireEvent.click(screen.getByTestId('settings-tab-providers'));
    await waitFor(() => expect(screen.getByTestId('provider-deepseek').textContent).toContain('DeepSeek'));
    const row = within(screen.getByTestId('provider-deepseek'));
    expect(row.getByText('configured')).toBeTruthy();
    expect(row.queryByRole('button', { name: 'Remove API key' })).toBeNull();
    expect(row.getByText(/different API key/)).toBeTruthy();
  });

  it('opens one editor in its own provider card, focuses it and cancels without writing', async () => {
    installFetch();
    vi.spyOn(api, 'providers').mockResolvedValue({ items: [
      { key: 'first', label: 'First', endpoint: 'https://first.invalid/v1', current: false, configured: true, can_remove_key: true },
      { key: 'second', label: 'Second', endpoint: 'https://second.invalid/v1', current: false, configured: false, can_remove_key: false },
    ] });
    const write = vi.spyOn(api, 'providerAction');
    const close = vi.fn();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={close} onChanged={() => {}} initialSection="providers" />);
    const first = within(await screen.findByTestId('provider-first'));
    const second = within(screen.getByTestId('provider-second'));
    expect(second.queryByRole('button', { name: 'Remove API key' })).toBeNull();
    const add = second.getByRole('button', { name: 'Add key' });
    fireEvent.click(add);
    const input = second.getByLabelText('Second API key') as HTMLInputElement;
    expect(document.activeElement).toBe(input);
    expect(input.type).toBe('password');
    fireEvent.change(input, { target: { value: 'test-draft' } });
    fireEvent.click(first.getByRole('button', { name: 'Update key' }));
    expect(second.queryByLabelText('Second API key')).toBeNull();
    expect((first.getByLabelText('First API key') as HTMLInputElement).value).toBe('');
    const endpoint = first.getByRole('button', { name: 'Base URL' });
    fireEvent.click(endpoint);
    const url = first.getByLabelText('First Base URL') as HTMLInputElement;
    expect(url.value).toBe('https://first.invalid/v1');
    fireEvent.keyDown(url, { key: 'Escape' });
    expect(document.activeElement).toBe(endpoint);
    expect(close).not.toHaveBeenCalled();
    const remove = first.getByRole('button', { name: 'Remove API key' });
    fireEvent.click(remove);
    const cancel = within(first.getByRole('alertdialog', { name: 'Remove API key for First' })).getByText('Cancel');
    expect(document.activeElement).toBe(cancel);
    fireEvent.click(cancel);
    expect(document.activeElement).toBe(remove);
    expect(write).not.toHaveBeenCalled();
  });

  it('retains a rejected key for retry, then reports the saved result on the same card', async () => {
    installFetch();
    const provider = { key: 'qianwen', label: 'Qianwen', endpoint: 'https://example.invalid/v1', current: false, configured: false, can_remove_key: false };
    const list = vi.spyOn(api, 'providers').mockResolvedValue({ items: [provider] });
    const pending = deferred<ActionResponse>();
    const write = vi.spyOn(api, 'providerAction').mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce({ ok: true, message: 'Key saved.', refresh_health: false });
    const changed = vi.fn();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={changed} initialSection="providers" />);
    const row = within(await screen.findByTestId('provider-qianwen'));
    fireEvent.click(row.getByRole('button', { name: 'Add key' }));
    const input = row.getByLabelText('Qianwen API key') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'synthetic-value' } });
    fireEvent.click(row.getByRole('button', { name: 'Save' }));
    // 新增密钥只需单次提交，不弹二次确认。
    expect(row.queryByRole('alertdialog')).toBeNull();
    expect(row.getByRole('status').textContent).toMatch(/Saving/);
    fireEvent.submit(row.getByRole('form'));
    expect(write).toHaveBeenCalledTimes(1);
    pending.resolve({ ok: false, message: 'Credential store is unavailable.', refresh_health: false });
    expect((await row.findByRole('alert')).textContent).toBe('Credential store is unavailable.');
    expect(input.value).toBe('synthetic-value');
    expect(changed).not.toHaveBeenCalled();
    list.mockResolvedValue({ items: [{ ...provider, configured: true, can_remove_key: true }] });
    fireEvent.click(row.getByRole('button', { name: 'Save' }));
    expect(await row.findByText('Key saved.')).toBeTruthy();
    expect(write).toHaveBeenLastCalledWith('qianwen', { action: 'set_key', api_key: 'synthetic-value' });
    expect(row.queryByRole('form')).toBeNull();
    expect(document.activeElement).toBe(row.getByRole('button', { name: 'Update key' }));
    expect(screen.queryByText('synthetic-value')).toBeNull();
    expect(changed).toHaveBeenCalledTimes(1);
    expect(row.getAllByRole('button').map(button => button.textContent))
      .toEqual(['Update key', 'Base URL', 'Remove API key']);
  });

  it('removes only the confirmed key, keeps the provider and restores focus after a retry', async () => {
    installFetch();
    const provider = { key: 'first', label: 'First', endpoint: 'https://first.invalid/v1', current: false, configured: true, can_remove_key: true };
    const shared = { ...provider, key: 'shared', label: 'Shared', can_remove_key: false };
    const list = vi.spyOn(api, 'providers').mockResolvedValue({ items: [provider, shared] });
    const write = vi.spyOn(api, 'providerAction')
      .mockResolvedValueOnce({ ok: false, message: 'Credential store unavailable.', refresh_health: false })
      .mockResolvedValueOnce({ ok: true, message: 'API key removed.', refresh_health: true });
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} initialSection="providers" />);
    const row = within(await screen.findByTestId('provider-first'));
    expect(within(screen.getByTestId('provider-shared')).queryByRole('button', { name: 'Remove API key' })).toBeNull();
    fireEvent.click(row.getByRole('button', { name: 'Remove API key' }));
    expect(write).not.toHaveBeenCalled();
    const dialog = within(row.getByRole('alertdialog', { name: 'Remove API key for First' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Remove key' }));
    expect((await row.findByRole('alert')).textContent).toBe('Credential store unavailable.');
    expect(write).toHaveBeenCalledWith('first', { action: 'remove_key', confirmed: true });
    list.mockResolvedValue({ items: [{ ...provider, configured: false, can_remove_key: false }, shared] });
    fireEvent.click(dialog.getByRole('button', { name: 'Remove key' }));
    expect(await row.findByText('no key')).toBeTruthy();
    expect(row.queryByRole('alertdialog')).toBeNull();
    expect(row.queryByRole('button', { name: 'Remove API key' })).toBeNull();
    expect(document.activeElement).toBe(row.getByRole('button', { name: 'Add key' }));
  });

  it('confirms Base URL saves and resets configured endpoints to the provider default', async () => {
    installFetch();
    const providers = [
      { key: 'custom', label: 'Custom', endpoint: 'https://custom.invalid/v1', default_endpoint: 'https://default.invalid/v1', current: false, configured: false, can_remove_key: false },
      { key: 'equal', label: 'Equal', endpoint: 'https://same.invalid/v1', default_endpoint: 'https://same.invalid/v1', current: false, configured: false, can_remove_key: false },
    ];
    vi.spyOn(api, 'providers').mockResolvedValue({ items: providers });
    const write = vi.spyOn(api, 'providerAction').mockResolvedValue({ ok: true, message: 'Base URL reset.', refresh_health: false });
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} initialSection="providers" />);
    let row = within(await screen.findByTestId('provider-custom'));
    const equalRow = within(screen.getByTestId('provider-equal'));
    fireEvent.click(equalRow.getByRole('button', { name: 'Base URL' }));
    expect((equalRow.getByRole('button', { name: 'Reset' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(equalRow.getByLabelText('Equal Base URL'), { key: 'Escape' });

    fireEvent.click(row.getByRole('button', { name: 'Base URL' }));
    const input = row.getByLabelText('Custom Base URL') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'https://new.invalid/v1' } });
    fireEvent.click(row.getByRole('button', { name: 'Save' }));
    expect(write).not.toHaveBeenCalled();
    const saveDialog = row.getByRole('alertdialog', { name: 'Confirm save Base URL for Custom' });
    expect(saveDialog.getAttribute('data-placement')).toBe('bottom');
    expect(within(saveDialog).getByText('Save Base URL for Custom?')).toBeTruthy();
    fireEvent.click(within(saveDialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(write).toHaveBeenCalledWith('custom', { action: 'set_endpoint', endpoint: 'https://new.invalid/v1' }));
    await waitFor(() => expect(row.queryByLabelText('Custom Base URL')).toBeNull());

    row = within(screen.getByTestId('provider-custom'));
    fireEvent.click(row.getByRole('button', { name: 'Base URL' }));
    const reset = row.getByRole('button', { name: 'Reset' }) as HTMLButtonElement;
    expect(reset.disabled).toBe(false);
    fireEvent.click(reset);
    expect(write).toHaveBeenCalledTimes(1);
    const resetDialog = row.getByRole('alertdialog', { name: 'Confirm reset Base URL for Custom' });
    expect(resetDialog.getAttribute('data-placement')).toBe('bottom');
    expect(within(resetDialog).getByText('Reset Custom Base URL to default (https://default.invalid/v1)?')).toBeTruthy();
    fireEvent.click(within(resetDialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(write).toHaveBeenLastCalledWith('custom', { action: 'reset_endpoint' }));
    expect(write).toHaveBeenCalledTimes(2);
  });

  it('prevents repeat refresh requests, preserves progress across tabs, and confirms unchanged results', async () => {
    installFetch();
    const pending = deferred<ModelSearchResponse>();
    const read = vi.spyOn(api, 'searchModels').mockReturnValue(pending.promise);
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    const button = screen.getByRole('button', { name: 'Refresh model list' });
    fireEvent.click(button);
    expect(button.getAttribute('aria-busy')).toBe('true');
    fireEvent.click(button);
    fireEvent.click(screen.getByTestId('settings-tab-providers'));
    expect(screen.queryByRole('button', { name: 'Refresh model list' })).toBeNull();
    fireEvent.click(screen.getByTestId('settings-tab-model'));
    expect(screen.getByRole('button', { name: 'Refresh model list' }).getAttribute('aria-busy')).toBe('true');
    pending.resolve({ items: [], unavailable_providers: [] });
    expect(await screen.findByText('Model list refreshed.')).toBeTruthy();
    expect(screen.getByText('No models available.')).toBeTruthy();
    // 切回 model 分区会再读一次列表（refresh=false），重复点击只允许存在一次真正的刷新。
    expect(read.mock.calls.filter(([, refresh]) => refresh)).toHaveLength(1);
    expect(read).toHaveBeenCalledWith('', true, expect.any(AbortSignal));
  });

  it('keeps existing options after an error and names unavailable providers on retry', async () => {
    installFetch();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('model-deepseek-deepseek-pro');
    const read = vi.spyOn(api, 'searchModels').mockRejectedValueOnce(new Error('Offline'))
      .mockResolvedValueOnce({ items: [], unavailable_providers: ['qianwen'] });
    const button = screen.getByRole('button', { name: 'Refresh model list' });
    fireEvent.click(button);
    expect((await screen.findByRole('alert')).textContent).toContain('Offline');
    expect(screen.getByTestId('model-deepseek-deepseek-pro')).toBeTruthy();
    fireEvent.click(button);
    expect(await screen.findByText(/Catalog unavailable for qianwen/)).toBeTruthy();
    expect(screen.queryByText('Model list refreshed.')).toBeNull();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it('uses the latest filter if it changes while a refresh is in flight', async () => {
    const lines = installFetch();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('model-deepseek-deepseek-pro');
    const pending = deferred<ModelSearchResponse>();
    vi.spyOn(api, 'searchModels').mockReturnValueOnce(pending.promise);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh model list' }));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'distant' } });
    pending.resolve({ items: [{ provider: 'other', model: 'distant', label: 'Distant', current: false }], unavailable_providers: [] });
    expect(await screen.findByTestId('model-other-distant')).toBeTruthy();
    expect(lines.filter(line => line.startsWith('search:'))).toEqual(['search:']);
  });

  it('discards a late catalog after changing the provider key', async () => {
    installFetch();
    const late = deferred<ModelSearchResponse>();
    const next = { provider: 'deepseek', model: 'new', label: 'New', current: false };
    const read = vi.spyOn(api, 'searchModels').mockReturnValueOnce(late.promise)
      .mockResolvedValue({ items: [next], unavailable_providers: [] });
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByTestId('settings-tab-providers'));
    const row = within(await screen.findByTestId('provider-deepseek'));
    fireEvent.click(row.getByRole('button', { name: 'Update key' }));
    fireEvent.change(row.getByLabelText('DeepSeek API key'), { target: { value: 'synthetic-value' } });
    fireEvent.click(row.getByRole('button', { name: 'Save' }));
    const updateDialog = row.getByRole('alertdialog', { name: 'Confirm update key for DeepSeek' });
    expect(updateDialog.getAttribute('data-placement')).toBe('bottom');
    expect(within(updateDialog).getByText('Update the saved API key for DeepSeek?')).toBeTruthy();
    fireEvent.click(within(updateDialog).getByRole('button', { name: 'Confirm' }));
    await row.findByText('Key saved.');
    fireEvent.click(screen.getByTestId('settings-tab-model'));
    await screen.findByTestId('model-deepseek-new');
    expect(read.mock.calls[0][2]?.aborted).toBe(true);
    late.resolve({ items: [{ ...next, model: 'old' }], unavailable_providers: [] });
    await late.promise;
    expect(screen.queryByTestId('model-deepseek-old')).toBeNull();
    expect(screen.getByTestId('model-deepseek-new')).toBeTruthy();
  });

  it('offers automatic, light and dark appearance choices', async () => {
    installFetch();
    const onTheme = vi.fn();
    render(
      <SettingsPanel
        health={HEALTH}
        theme="auto"
        onTheme={onTheme}
        onClose={() => {}}
        onChanged={() => {}}

      />,
    );
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByTestId('settings-tab-appearance'));
    const system = screen.getByRole('radio', { name: 'System', checked: true });
    fireEvent.keyDown(system, { key: 'ArrowLeft' });
    expect(onTheme).toHaveBeenCalledWith('dark');
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'Dark' }));
    fireEvent.click(screen.getByRole('radio', { name: 'Light' }));
    expect(onTheme).toHaveBeenCalledWith('light');
  });

  it('opens the Remote tab only when selected and renders remote route controls', async () => {
    installFetch();
    const read = vi.spyOn(api, 'remoteSettings').mockResolvedValue({
      configured: true,
      domain: 'tunnel.example.test',
      share_active: false,
      auto_route: false,
      preferred_route: '',
      candidates: [
        { key: 'ap', url: 'https://ap.example.test' },
        { key: 'jp', url: 'https://jp.example.test' },
        { key: 'au', url: 'https://au.example.test' },
      ],
      scores: [],
      scores_at: null,
      runtime: null,
    });
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} initialSection="remote" />);
    expect(await screen.findByTestId('remote-scores')).toBeTruthy();
    expect(screen.getByTestId('settings-remote').hidden).toBe(false);
    expect(read).toHaveBeenCalledTimes(1);
    const tabs = screen.getAllByRole('button').filter(button => button.getAttribute('data-testid')?.startsWith('settings-tab-'));
    expect(tabs.map(tab => tab.getAttribute('data-testid'))).toEqual([
      'settings-tab-model',
      'settings-tab-appearance',
      'settings-tab-providers',
      'settings-tab-search',
      'settings-tab-remote',
      'settings-tab-usage',
      'settings-tab-shortcuts',
      'settings-tab-about',
    ]);
    fireEvent.click(screen.getByTestId('settings-tab-about'));
    expect(screen.getByTestId('settings-remote').hidden).toBe(true);
    expect(screen.getByTestId('providers-section').style.display).toBe('none');
    fireEvent.click(screen.getByTestId('settings-tab-remote'));
    expect(await screen.findByTestId('remote-scores')).toBeTruthy();
  });

  it('opens the Usage tab and shows LLM token totals', async () => {
    installFetch();
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByTestId('settings-tab-usage'));
    const usage = await screen.findByTestId('settings-usage');
    expect(within(usage).getByText('LLM token usage recorded on this device.')).toBeTruthy();
    const totals = within(usage).getByTestId('usage-totals');
    expect(totals.textContent).toContain((15).toLocaleString());
    expect(totals.textContent).toContain((2).toLocaleString());
    expect(within(usage).getAllByText('No usage recorded yet.')).toHaveLength(3);
  });

  it('reports the build info without exposing any secret', async () => {
    installFetch();
    render(
      <SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByTestId('settings-tab-about'));
    const about = screen.getByTestId('settings-about');
    expect(about.textContent).toContain('0.4.0.dev0');
    expect(about.textContent).not.toMatch(/sk-/);
    expect(within(about).getByRole('link', { name: 'Shardkiht' }).getAttribute('href')).toBe('https://github.com/Shardkiht');
    expect(within(about).getByRole('link', { name: 'github.com/Shardkiht/syvrio' }).getAttribute('href')).toBe('https://github.com/Shardkiht/syvrio');
    fireEvent.click(screen.getByRole('button', { name: 'Shortcuts' }));
    const shortcuts = within(screen.getByRole('region', { name: 'Keyboard shortcuts' }));
    for (const { keys } of SHORTCUT_HELP) expect(shortcuts.getByText(keys)).toBeTruthy();
  });

  it('switches interface language between English and Chinese from Appearance', async () => {
    installFetch();
    render(
      <SettingsPanel
        health={HEALTH}
        theme="auto"
        onTheme={() => {}}
        onClose={() => {}}
        onChanged={() => {}}
      />,
    );
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByRole('button', { name: 'Appearance' }));
    const appearance = screen.getByTestId('settings-appearance');
    expect(within(appearance).getByText('Language')).toBeTruthy();
    fireEvent.click(screen.getByTestId('language-zh'));
    expect(screen.getByRole('button', { name: '外观' })).toBeTruthy();
    expect(within(appearance).getByText('颜色主题')).toBeTruthy();
    expect(within(appearance).getByText('语言')).toBeTruthy();
    expect(document.documentElement.lang).toBe('zh-CN');
    expect(window.localStorage.getItem('syvrio.language')).toBe('zh');
    fireEvent.click(screen.getByTestId('language-en'));
    expect(screen.getByRole('button', { name: 'Appearance' })).toBeTruthy();
    expect(within(appearance).getByText('Language')).toBeTruthy();
    expect(document.documentElement.lang).toBe('en');
  });

  it('records a custom shortcut, reports a conflict, and resets to defaults', async () => {
    installFetch();
    const onShortcutsChange = vi.fn();
    render(
      <SettingsPanel
        health={HEALTH}
        theme="auto"
        onTheme={() => {}}
        onClose={() => {}}
        onChanged={() => {}}
        shortcutOverrides={{}}
        onShortcutsChange={onShortcutsChange}
      />,
    );
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByRole('button', { name: 'Shortcuts' }));
    const paletteRow = within(screen.getByText('Open the command palette').closest('.settings-key-row') as HTMLElement);
    fireEvent.click(paletteRow.getByRole('button', { name: 'Change' }));
    const capture = screen.getByRole('button', { name: 'Press a shortcut for Open the command palette' });
    fireEvent.keyDown(capture, { key: 'k', ctrlKey: true, altKey: true });
    expect(onShortcutsChange).not.toHaveBeenCalled();
    const shortcutDialog = screen.getByRole('alertdialog', { name: 'Set shortcut for Open the command palette to Ctrl+Alt+K?' });
    expect(shortcutDialog.getAttribute('data-placement')).toBe('bottom');
    fireEvent.click(within(shortcutDialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onShortcutsChange).toHaveBeenCalledWith({ palette: 'Ctrl+Alt+K' }));
    expect(screen.getByText('Shortcuts saved.')).toBeTruthy();

    const newChatRow = within(screen.getByText('Start a new chat').closest('.settings-key-row') as HTMLElement);
    fireEvent.click(newChatRow.getByRole('button', { name: 'Change' }));
    const newChatCapture = screen.getByRole('button', { name: 'Press a shortcut for Start a new chat' });
    fireEvent.keyDown(newChatCapture, { key: 'm', altKey: true });
    expect(await screen.findByText('Alt+M is already used by model choices.')).toBeTruthy();
    expect(onShortcutsChange).toHaveBeenCalledTimes(1);
  });

  it('records macOS Option combinations by physical key and ignores IME composition', async () => {
    installFetch();
    const onShortcutsChange = vi.fn();
    render(
      <SettingsPanel
        health={HEALTH}
        theme="auto"
        onTheme={() => {}}
        onClose={() => {}}
        onChanged={() => {}}
        shortcutOverrides={{}}
        onShortcutsChange={onShortcutsChange}
      />,
    );
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByRole('button', { name: 'Shortcuts' }));
    const paletteRow = within(screen.getByText('Open the command palette').closest('.settings-key-row') as HTMLElement);
    fireEvent.click(paletteRow.getByRole('button', { name: 'Change' }));
    const capture = screen.getByRole('button', { name: 'Press a shortcut for Open the command palette' });
    fireEvent.keyDown(capture, { key: 'π', code: 'KeyP', altKey: true, keyCode: 229 });
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(onShortcutsChange).not.toHaveBeenCalled();

    fireEvent.keyDown(capture, { key: 'π', code: 'KeyP', altKey: true });
    const dialog = screen.getByRole('alertdialog', { name: 'Set shortcut for Open the command palette to Alt+P?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onShortcutsChange).toHaveBeenCalledWith({ palette: 'Alt+P' }));
  });

  it('confirms shortcut resets before saving defaults', async () => {
    installFetch();
    const onShortcutsChange = vi.fn();
    render(
      <SettingsPanel
        health={HEALTH}
        theme="auto"
        onTheme={() => {}}
        onClose={() => {}}
        onChanged={() => {}}
        shortcutOverrides={{ palette: 'Ctrl+Alt+K' }}
        onShortcutsChange={onShortcutsChange}
      />,
    );
    await screen.findByTestId('model-deepseek-deepseek-pro');
    fireEvent.click(screen.getByRole('button', { name: 'Shortcuts' }));
    const shortcuts = within(screen.getByRole('region', { name: 'Keyboard shortcuts' }));
    const paletteRow = within(screen.getByText('Open the command palette').closest('.settings-key-row') as HTMLElement);

    fireEvent.click(shortcuts.getByRole('button', { name: 'Reset all' }));
    const resetAll = shortcuts.getByRole('alertdialog', { name: 'Reset all custom keyboard shortcuts to defaults?' });
    expect(resetAll.getAttribute('data-placement')).toBe('bottom');
    fireEvent.click(within(resetAll).getByRole('button', { name: 'Cancel' }));
    expect(onShortcutsChange).not.toHaveBeenCalled();

    fireEvent.click(shortcuts.getByRole('button', { name: 'Reset all' }));
    const resetAllAgain = shortcuts.getByRole('alertdialog', { name: 'Reset all custom keyboard shortcuts to defaults?' });
    fireEvent.click(within(resetAllAgain).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onShortcutsChange).toHaveBeenCalledWith({}));
    onShortcutsChange.mockClear();

    fireEvent.click(paletteRow.getByRole('button', { name: 'Reset' }));
    const resetOne = paletteRow.getByRole('alertdialog', { name: 'Reset shortcut for Open the command palette to default?' });
    expect(resetOne.getAttribute('data-placement')).toBe('bottom');
    fireEvent.click(within(resetOne).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onShortcutsChange).toHaveBeenCalledWith({}));
  });

  it('groups up to 6 recent models first in recency order and keeps all models below', async () => {
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/settings/models?')) {
        return json({
          items: [
            { provider: 'sensenova', model: 'current', label: 'Current', current: true, recent: true },
            { provider: 'sensenova', model: 'prev-1', label: 'Prev 1', current: false, recent: true },
            { provider: 'siliconflow', model: 'prev-2', label: 'Prev 2', current: false, recent: true },
            { provider: 'siliconflow', model: 'prev-3', label: 'Prev 3', current: false, recent: true },
            { provider: 'qianwen', model: 'prev-4', label: 'Prev 4', current: false, recent: true },
            { provider: 'qianwen', model: 'prev-5', label: 'Prev 5', current: false, recent: true },
            { provider: 'qianwen', model: 'prev-6-overflow', label: 'Prev 6', current: false, recent: true },
            { provider: 'deepseek', model: 'other-a', label: 'Other A', current: false, recent: false },
          ],
          unavailable_providers: [],
        });
      }
      if (url === '/api/commands' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body ?? '{}')) as { line: string };
        if (body.line === '/think') {
          return json(commandResult({ command: 'think', data: { current: '', options: [] } }));
        }
        return json(commandResult({ command: 'context', data: { current: 100000, options: [100000] } }));
      }
      return json({ items: [] });
    });

    render(
      <SettingsPanel health={{ ...HEALTH, provider: 'sensenova', model: 'current' }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );

    const recentGroup = await screen.findByTestId('settings-models-recent');
    const otherGroup = screen.getByTestId('settings-models-other');
    const recentLabels = within(recentGroup).getAllByRole('button').map((button) => button.textContent);
    const otherLabels = Array.from(otherGroup.querySelectorAll<HTMLButtonElement>('.model-choice'))
      .map((button) => button.textContent);

    expect(recentLabels).toEqual(['Current', 'Prev 1', 'Prev 2', 'Prev 3', 'Prev 4', 'Prev 5']);
    expect(otherLabels).toEqual(['Other A', 'Prev 4', 'Prev 5', 'Prev 6', 'Current', 'Prev 1', 'Prev 2', 'Prev 3']);

    // 搜索时切回直接匹配列表，不显示空分组标题
    const search = screen.getByRole('searchbox', { name: 'Search models by name' });
    fireEvent.change(search, { target: { value: 'Other' } });
    expect(screen.queryByTestId('settings-models-recent')).toBeNull();
    expect(screen.getByRole('button', { name: 'Other A' })).toBeTruthy();
  });

  it('keeps model order stable while switching in Settings and updates Recent order for the next open', async () => {
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/settings/models?')) {
        return json({
          items: [
            { provider: 'sensenova', model: 'm1', label: 'M1', current: true, recent: true },
            { provider: 'sensenova', model: 'm2', label: 'M2', current: false, recent: true },
            { provider: 'sensenova', model: 'm3', label: 'M3', current: false, recent: false },
          ],
          unavailable_providers: [],
        });
      }
      if (url === '/api/commands' && init?.method === 'POST') {
        return json(commandResult({ command: 'context', data: { current: 100000, options: [100000] } }));
      }
      return json({ items: [] });
    });

    const { rerender } = render(
      <SettingsPanel health={{ ...HEALTH, provider: 'sensenova', model: 'm1' }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );
    expect(within(await screen.findByTestId('settings-models-recent')).getAllByRole('button').map(b => b.textContent)).toEqual(['M1', 'M2']);

    // 面板打开期间切换模型：原地更新选中态，不立即重排跳动。
    rerender(
      <SettingsPanel health={{ ...HEALTH, provider: 'sensenova', model: 'm3' }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );
    expect(within(screen.getByTestId('settings-models-recent')).getAllByRole('button').map(b => b.textContent)).toEqual(['M1', 'M2']);
    expect(screen.getByRole('button', { name: 'M3' }).getAttribute('aria-pressed')).toBe('true');

    rerender(
      <SettingsPanel health={{ ...HEALTH, provider: 'sensenova', model: 'm2' }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );
    expect(within(screen.getByTestId('settings-models-recent')).getAllByRole('button').map(b => b.textContent)).toEqual(['M1', 'M2']);
    expect(within(screen.getByTestId('settings-models-recent')).getByRole('button', { name: 'M2' }).getAttribute('aria-pressed')).toBe('true');
    expect(within(screen.getByTestId('settings-models-other')).getByRole('button', { name: 'M2' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('filters providers by label, key, or endpoint in place', async () => {
    installFetch();
    vi.spyOn(api, 'providers').mockResolvedValue({
      items: [
        { key: 'openai', label: 'OpenAI', endpoint: 'https://api.openai.com/v1', current: true, configured: true, can_remove_key: false },
        { key: 'sensenova', label: '商汤 SenseNova', endpoint: 'https://api.sensenova.cn/v1', current: false, configured: false, can_remove_key: false },
      ],
    });
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} initialSection="providers" />);
    await screen.findByTestId('provider-openai');
    const search = screen.getByRole('searchbox', { name: 'Search providers' });
    fireEvent.change(search, { target: { value: 'sensenova' } });
    expect(screen.queryByTestId('provider-openai')).toBeNull();
    expect(screen.getByTestId('provider-sensenova')).toBeTruthy();
    fireEvent.change(search, { target: { value: 'api.openai.com' } });
    expect(screen.getByTestId('provider-openai')).toBeTruthy();
    expect(screen.queryByTestId('provider-sensenova')).toBeNull();
    fireEvent.change(search, { target: { value: 'missing-provider' } });
    expect(screen.getByText('No matching providers.')).toBeTruthy();
  });

  it('shows full model name tooltip on hover only when the label is truncated', async () => {
    installFetch();
    render(
      <>
        <TooltipLayer />
        <SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />
      </>,
    );
    const longButton = await screen.findByTestId('model-deepseek-deepseek-pro');
    const shortButton = screen.getByTestId('model-other-distant');
    const longSpan = longButton.querySelector('span')!;
    const shortSpan = shortButton.querySelector('span')!;

    Object.defineProperty(longSpan, 'clientWidth', { configurable: true, value: 120 });
    Object.defineProperty(longSpan, 'scrollWidth', { configurable: true, value: 260 });
    Object.defineProperty(shortSpan, 'clientWidth', { configurable: true, value: 180 });
    Object.defineProperty(shortSpan, 'scrollWidth', { configurable: true, value: 120 });

    fireEvent.pointerOver(longButton);
    expect(screen.getByRole('tooltip').textContent).toBe('deepseek-pro');

    fireEvent.pointerOut(longButton);
    expect(screen.queryByRole('tooltip')).toBeNull();

    fireEvent.pointerOver(shortButton);
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('groups models by provider with clean model names and supports collapsing provider sections', async () => {
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/settings/models?')) {
        return json({
          items: [
            { provider: 'siliconflow', provider_label: 'SiliconFlow', model: 'Qwen2.5-72B', label: 'SiliconFlow · Qwen2.5-72B', current: false, recent: false },
            { provider: 'siliconflow', provider_label: 'SiliconFlow', model: 'Qwen2.5-7B', label: 'SiliconFlow · Qwen2.5-7B', current: false, recent: false },
            { provider: 'sensenova', provider_label: '商汤 SenseNova', model: 'kimi-k3', label: '商汤 SenseNova · kimi-k3', current: false, recent: false },
            { provider: 'amd', provider_label: 'AMD Radeon Cloud', model: 'Qwen3.8-27B', label: 'AMD Radeon Cloud · Qwen3.8-27B', current: false, recent: false },
            { provider: 'amd', provider_label: 'AMD Radeon Cloud', model: 'DeepSeek-V4.1-Flash', label: 'AMD Radeon Cloud · DeepSeek-V4.1-Flash', current: true, recent: false },
          ],
          unavailable_providers: [],
        });
      }
      if (url === '/api/commands' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body ?? '{}')) as { line: string };
        if (body.line === '/think') {
          return json(commandResult({ command: 'think', data: { current: '', options: [] } }));
        }
        return json(commandResult({ command: 'context', data: { current: 100000, options: [100000] } }));
      }
      return json({ items: [] });
    });

    render(
      <SettingsPanel health={{ ...HEALTH, provider: 'amd', model: 'DeepSeek-V4.1-Flash' }} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />,
    );

    const amdToggle = await screen.findByTestId('model-provider-toggle-amd');
    expect(amdToggle.getAttribute('aria-expanded')).toBe('true');
    expect(amdToggle.textContent).toContain('AMD Radeon Cloud');

    // 供应商按首字母排序（英文 A–Z 在前，中文按拼音在后），组内模型按 A–Z 自然排序
    const otherSection = screen.getByTestId('settings-models-other');
    const providerOrder = Array.from(otherSection.querySelectorAll<HTMLElement>('.model-provider-name'))
      .map((el) => el.textContent);
    expect(providerOrder).toEqual(['AMD Radeon Cloud', 'SiliconFlow', '商汤 SenseNova']);

    const amdModels = Array.from(screen.getByTestId('model-provider-all-amd').querySelectorAll<HTMLButtonElement>('.model-choice'))
      .map((btn) => btn.textContent);
    expect(amdModels).toEqual(['DeepSeek-V4.1-Flash', 'Qwen3.8-27B']);

    const sfModels = Array.from(screen.getByTestId('model-provider-all-siliconflow').querySelectorAll<HTMLButtonElement>('.model-choice'))
      .map((btn) => btn.textContent);
    expect(sfModels).toEqual(['Qwen2.5-7B', 'Qwen2.5-72B']);

    // 点击供应商分组标题可收起，再点展开
    fireEvent.click(amdToggle);
    expect(amdToggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByTestId('model-amd-DeepSeek-V4.1-Flash').getAttribute('tabindex')).toBe('-1');

    fireEvent.click(amdToggle);
    expect(amdToggle.getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByTestId('model-amd-DeepSeek-V4.1-Flash').getAttribute('tabindex')).toBeNull();
  });
});
