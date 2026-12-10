import type { SessionInfo } from '../../types';

/** 侧栏分组顺序固定为最近到更早，组内保持后端给出的排序。 */
export const SESSION_GROUPS = [
  { key: 'pinned', label: 'Pinned' },
  { key: 'today', label: 'Today' },
  { key: 'yesterday', label: 'Yesterday' },
  { key: 'week', label: 'Previous 7 days' },
  { key: 'older', label: 'Older' },
] as const;

export type SessionGroupKey = (typeof SESSION_GROUPS)[number]['key'];

const DAY = 86_400_000;

function startOfDay(value: Date): number {
  return new Date(value.getFullYear(), value.getMonth(), value.getDate()).getTime();
}

/** 与今天相差的本地自然日数；缺失或无法解析的时间归入更早。 */
function daysAgo(value: string | undefined, now: Date): number {
  if (!value) return Number.POSITIVE_INFINITY;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return Number.POSITIVE_INFINITY;
  return Math.round((startOfDay(now) - startOfDay(parsed)) / DAY);
}

/** 置顶会话归入独立分组；其余按最后一次活动所在自然日归类，未来时间戳按今天处理。 */
export function sessionGroupKey(session: SessionInfo, now = new Date()): SessionGroupKey {
  if (session.pinned_at) return 'pinned';
  const days = daysAgo(session.last_message_at ?? session.updated_at ?? session.started_at, now);
  if (days <= 0) return 'today';
  if (days === 1) return 'yesterday';
  if (days <= 7) return 'week';
  return 'older';
}

/** 只保留有会话的分组，避免侧栏出现空标题。 */
export function groupSessions(sessions: SessionInfo[], now = new Date()) {
  const buckets = new Map<SessionGroupKey, SessionInfo[]>();
  for (const session of sessions) {
    const key = sessionGroupKey(session, now);
    const rows = buckets.get(key);
    if (rows) rows.push(session);
    else buckets.set(key, [session]);
  }
  return SESSION_GROUPS.filter(group => buckets.has(group.key))
    .map(group => ({ ...group, rows: buckets.get(group.key) as SessionInfo[] }));
}
