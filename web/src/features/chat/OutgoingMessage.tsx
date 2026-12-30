import { useRef } from 'react';
import { useT } from '../../shared/i18n';
import { RefreshIcon } from '../../shared/Icons';
import { DraftAttachmentIcon, isPreviewableImageFile } from './AttachmentImage';
import type { Delivery } from './useDeliveries';

export function OutgoingMessage({ item, retry, discard }: {
  item: Delivery;
  retry: (item: Delivery) => Promise<void>;
  discard: (id: string) => void;
}) {
  const t = useT();
  const errorId = `delivery-error-${item.id}`;
  // 刷新后从 outbox 恢复的失败消息一开始就带 error，不播放新发送弹出动画。
  const animateOnMount = useRef(!item.error).current;
  const returning = Boolean(item.returning);
  const hasText = Boolean(item.text);
  const hasAttachments = item.attachments.length > 0;
  const status = item.error ? (
    <button type="button" className="delivery-retry" aria-label={t('Retry delivery')} aria-describedby={errorId}
      onClick={() => void retry(item)}><RefreshIcon size={16} /></button>
  ) : !item.receipt && !returning ? (
    <span
      className={`delivery-dots${item.inserting ? ' delivery-dots-immediate' : ''}`}
      role="status"
      aria-label={item.inserting ? t('Inserting message') : t('Sending message')}
    >
      <i /><i /><i />
    </span>
  ) : null;
  const content = (
    <div
      className={`turn user outgoing${returning ? ' is-returning' : ''}`}
      data-testid={returning ? 'returning-user-message' : 'user-message'}
      data-submission-id={item.id}
      data-send-enter={animateOnMount ? 'true' : undefined}
      aria-hidden={returning || undefined}
    >
      {hasText && (
        <div className="delivery-line">
          {!hasAttachments && status}
          <div className="bubble">{item.text}</div>
        </div>
      )}
      {hasAttachments && (
        <div className="delivery-line delivery-line-attachments">
          {status}
          <ul className="message-attachments" aria-label={t('Message attachments')}>
            {item.attachments.map((file, index) => {
              const localFile = item.files?.[index];
              const previewImage = localFile && isPreviewableImageFile(localFile) && typeof URL.createObjectURL === 'function';
              return <li key={file.id}>
                {previewImage ? <DraftAttachmentIcon file={localFile} draft={false} /> : <span className="message-file-link">{file.name}</span>}
              </li>;
            })}
          </ul>
        </div>
      )}
      {!hasText && !hasAttachments && status && (
        <div className="delivery-line">{status}</div>
      )}
      {item.error ? (
        <div className="delivery-error">
          <span id={errorId} role="status">{t(item.error)}</span>
          <button type="button" onClick={() => discard(item.id)}>{t('Dismiss')}</button>
        </div>
      ) : (
        /* 预留与正式 UserRow 底部 .message-meta 等高的占位，避免回执接管时气泡上下跳动。 */
        <div className="message-meta message-meta-placeholder" aria-hidden="true" />
      )}
    </div>
  );
  if (!item.inserting) return content;
  return (
    <div className={`outgoing-slot${returning ? ' is-returning' : ''}`}>
      <div className="outgoing-slot-clip">{content}</div>
    </div>
  );
}
