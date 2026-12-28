import { useId, useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { sortTopicsByEntries, topicLabels, type TopicListItem } from './commands';
import { TopicSelect } from './TopicSelect';

export function TopicEditor({
  item,
  allTopics,
  onCancel,
  onSaved,
  onMerged,
}: {
  item: TopicListItem;
  allTopics: TopicListItem[];
  onCancel: () => void;
  onSaved: (updated: TopicListItem) => void;
  onMerged: (targetTopic: string, moved: number) => void;
}) {
  const t = useT();
  const initial = topicLabels(item.topic, item.title);
  const [title, setTitle] = useState(initial.title);
  const [category, setCategory] = useState(initial.category);
  const [description, setDescription] = useState(item.description ?? '');
  const [confirm, setConfirm] = useState<'save' | 'merge' | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  // 按条目数降序排列，把主力大主题排在合并目标下拉最上方。
  const otherTopics = sortTopicsByEntries(allTopics.filter((row) => row.topic !== item.topic));
  const [mergeTarget, setMergeTarget] = useState(otherTopics[0]?.topic ?? '');
  const categoriesListId = useId();

  const existingCategories = Array.from(
    new Set(
      allTopics
        .map((row) => topicLabels(row.topic, row.title).category)
        .filter(Boolean),
    ),
  );

  const normalizedCategory = category.trim().replace(/^\/+|\/+$/g, '');
  const dirty =
    title.trim() !== initial.title
    || normalizedCategory !== initial.category
    || description.trim() !== (item.description ?? '').trim();

  const selectedTarget = otherTopics.find((row) => row.topic === mergeTarget);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    if (busy) return;
    if (confirm !== null) setConfirm(null);
    else onCancel();
  }

  async function save() {
    setBusy(true);
    setError('');
    try {
      const updated = await api.updateTopic(
        item.topic,
        title.trim(),
        description.trim(),
        normalizedCategory,
      );
      setConfirm(null);
      onSaved(updated);
    } catch (err) {
      setError(describeError(err));
      setConfirm(null);
    } finally {
      setBusy(false);
    }
  }

  async function merge() {
    if (!mergeTarget) return;
    setBusy(true);
    setError('');
    try {
      const result = await api.mergeTopic(item.topic, mergeTarget);
      setConfirm(null);
      onMerged(result.target, result.moved);
    } catch (err) {
      setError(describeError(err));
      setConfirm(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="topic-editor-page"
      role="region"
      aria-label={t('Edit topic')}
      onKeyDown={handleKeyDown}
    >
      <div className="topic-editor-body">
        <div className="topic-editor-fields">
          <div className="topic-editor-row">
            <label className="topic-field">
              <span>{t('Title')}</span>
              <input
                autoFocus
                maxLength={120}
                value={title}
                disabled={confirm !== null || busy}
                onChange={(event) => {
                  setTitle(event.target.value);
                  setError('');
                }}
              />
            </label>
            <label className="topic-field">
              <span>{t('Category (optional)')}</span>
              <input
                list={categoriesListId}
                maxLength={120}
                placeholder={t('Leave blank for ungrouped')}
                value={category}
                disabled={confirm !== null || busy}
                onChange={(event) => {
                  setCategory(event.target.value);
                  setError('');
                }}
              />
            </label>
          </div>
          <datalist id={categoriesListId}>
            {existingCategories.map((cat) => (
              <option key={cat} value={cat} />
            ))}
          </datalist>
          <label className="topic-field topic-field-desc">
            <span>{t('Description')}</span>
            <textarea
              rows={3}
              maxLength={500}
              placeholder={t('Describe what memories belong in this topic to guide AI classification')}
              value={description}
              readOnly={confirm !== null || busy}
              onChange={(event) => {
                setDescription(event.target.value);
                setError('');
              }}
            />
          </label>
        </div>

        {error && <p className="topic-editor-error" role="alert">{error}</p>}

        {otherTopics.length > 0 && (
          <section className="topic-merge-box">
            <div className="topic-merge-head">
              <label className="topic-merge-label" htmlFor={`${categoriesListId}-merge`}>
                {t('Merge into another topic')}
              </label>
              <p className="topic-merge-hint">
                {t('Move all memories from this topic into the target topic and remove this one.')}
              </p>
            </div>
            <div className="topic-merge-row">
              <TopicSelect
                id={`${categoriesListId}-merge`}
                ariaLabel={t('Merge target')}
                value={mergeTarget}
                options={otherTopics}
                disabled={confirm !== null || busy}
                onChange={(next) => {
                  setMergeTarget(next);
                  setError('');
                }}
              />
              <span className="confirm-anchor">
                <button
                  type="button"
                  className="topic-btn topic-btn-danger"
                  disabled={busy || !mergeTarget}
                  aria-expanded={confirm === 'merge'}
                  onClick={() => setConfirm((current) => (current === 'merge' ? null : 'merge'))}
                >
                  {t('Merge topic')}
                </button>
                <ConfirmPopover
                  open={confirm === 'merge'}
                  onDismiss={() => setConfirm(null)}
                  busy={busy}
                  placement="bottom"
                  align="end"
                  role="group"
                  ariaLabel={t('Confirm topic merge')}
                >
                  <p>
                    {t('Move all memories from {source} into {target} and remove this topic?', {
                      source: initial.title,
                      target: selectedTarget ? topicLabels(selectedTarget.topic, selectedTarget.title).title : mergeTarget,
                    })}
                  </p>
                  <div className="confirm-popover-actions">
                    <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>{t('Back')}</button>
                    <button type="button" className="is-danger" disabled={busy} onClick={() => void merge()}>
                      {busy ? t('Merging…') : t('Confirm merge')}
                    </button>
                  </div>
                </ConfirmPopover>
              </span>
            </div>
          </section>
        )}
      </div>

      <footer className="topic-editor-footer">
        <button type="button" className="topic-btn" disabled={busy} onClick={onCancel}>
          {t('Cancel')}
        </button>
        <span className="confirm-anchor">
          <button
            type="button"
            className="topic-btn topic-btn-primary"
            disabled={busy || !title.trim() || !dirty}
            aria-expanded={confirm === 'save'}
            onClick={() => setConfirm((current) => (current === 'save' ? null : 'save'))}
          >
            {t('Save')}
          </button>
          <ConfirmPopover
            open={confirm === 'save'}
            onDismiss={() => setConfirm(null)}
            busy={busy}
            placement="bottom"
            align="end"
            role="group"
            ariaLabel={t('Confirm topic save')}
          >
            <p>{t('Save changes to this topic?')}</p>
            <div className="confirm-popover-actions">
              <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>{t('Back')}</button>
              <button type="button" className="is-primary" disabled={busy} onClick={() => void save()}>
                {busy ? t('Saving…') : t('Confirm save')}
              </button>
            </div>
          </ConfirmPopover>
        </span>
      </footer>
    </div>
  );
}
