import { describeError } from '../../shared/errors';
import { tNow, useT } from '../../shared/i18n';
import { useRef, useState } from 'react';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { isComposing } from '../../shared/shortcuts';
import type { SessionInfo } from '../../types';

type TitleEdit = { value: string; saving?: boolean; error?: string };

/** 历史存量会话的默认标题，仅用于判断是否为未命名会话。 */
export const UNTITLED_SESSION = '未命名会话';
/** 后端当前返回的默认标题，仅用于判断是否为未命名会话。 */
export const BACKEND_UNTITLED_SESSION = 'Untitled session';
const PREVIEW_LENGTH = 15;

export function isUntitledTitle(title: string | null | undefined): boolean {
  return !title || title === UNTITLED_SESSION || title === BACKEND_UNTITLED_SESSION;
}

export function sessionPreviewTitle(session: SessionInfo, firstMessage?: string): string {
  if (!isUntitledTitle(session.title)) return session.title;
  const preview = Array.from(firstMessage ?? '').slice(0, PREVIEW_LENGTH).join('');
  return preview || tNow('Untitled conversation');
}

export function useSessionTitleEdits(rename: (id: string, title: string) => Promise<void>) {
  const [edits, setEdits] = useState<Record<string, TitleEdit>>({});
  const pending = useRef(new Set<string>());

  function set(id: string, edit: TitleEdit) {
    setEdits(current => ({ ...current, [id]: edit }));
  }
  function discard(id: string) {
    setEdits(current => {
      const next = { ...current };
      delete next[id];
      return next;
    });
  }
  async function save(session: SessionInfo) {
    const { id } = session;
    const edit = edits[id];
    if (!edit || pending.current.has(id)) return;
    const title = edit.value.trim();
    if (!title || title === session.title) {
      discard(id);
      return;
    }
    pending.current.add(id);
    set(id, { value: title, saving: true });
    try {
      await rename(id, title);
      discard(id);
    } catch (failure) {
      set(id, { value: title, error: describeError(failure) });
    } finally {
      pending.current.delete(id);
    }
  }
  return { edits, set, discard, save };
}

export function SessionTitle({ session, editor }: {
  session: SessionInfo; editor: ReturnType<typeof useSessionTitleEdits>;
}) {
  const t = useT();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const edit = editor.edits[session.id];
  const untitled = isUntitledTitle(session.title);
  const value = edit?.value ?? (untitled ? t('Untitled conversation') : session.title);
  const dirty = Boolean(edit) && edit.value.trim() !== (session.title ?? '') && edit.value.trim() !== '';

  function closeConfirm() {
    setConfirmOpen(false);
    if (!edit?.saving) editor.discard(session.id);
  }

  function confirmSave() {
    setConfirmOpen(false);
    void editor.save(session);
  }

  return <div className="topbar-title session-name">
    <label className="session-name-field">
      <span className="session-name-width" aria-hidden="true">{value}</span>
      <input type="text" aria-label={t('Conversation title')}
        autoComplete="off" enterKeyHint="done" value={value}
        readOnly={edit?.saving} aria-invalid={!!edit?.error}
        aria-describedby={edit?.error ? 'session-title-error' : undefined}
        onFocus={event => event.currentTarget.select()}
        onChange={event => editor.set(session.id, { value: event.target.value })}
        onBlur={() => {
          if (!confirmOpen && !edit?.saving) editor.discard(session.id);
        }}
        onKeyDown={event => {
          if (isComposing(event) || (event.key !== 'Enter' && event.key !== 'Escape')) return;
          event.preventDefault();
          event.stopPropagation();
          if (event.key === 'Escape') {
            setConfirmOpen(false);
            if (!edit?.saving) editor.discard(session.id);
            event.currentTarget.blur();
            return;
          }
          if (edit?.saving) return;
          if (dirty) setConfirmOpen(true);
          else {
            editor.discard(session.id);
            event.currentTarget.blur();
          }
        }} />
    </label>
    <ConfirmPopover
      open={confirmOpen}
      onDismiss={closeConfirm}
      onSubmit={confirmSave}
      busy={edit?.saving}
      placement="bottom"
      align="start"
      ariaLabel={t('Rename session')}
      testId="session-title-confirm"
    >
      <p>{t('Save the new title for this conversation?')}</p>
      <div className="confirm-popover-actions">
        <button type="button" autoFocus disabled={edit?.saving} onClick={closeConfirm}>{t('Cancel')}</button>
        <button type="button" className="is-primary" disabled={edit?.saving} aria-busy={edit?.saving || undefined} onClick={confirmSave}>
          {t('Confirm')}
        </button>
      </div>
    </ConfirmPopover>
    {/* 保存/报错提示走绝对定位浮标，不参与顶栏高度计算，避免按钮垂直抖动。 */}
    {edit?.saving && <small className="session-name-status" role="status">{t('Saving…')}</small>}
    {edit?.error && <small className="session-name-status is-error" role="alert" id="session-title-error">{edit.error}</small>}
  </div>;
}
