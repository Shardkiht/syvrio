import type { ReactNode } from 'react';

interface IconProps {
  size?: number;
  className?: string;
}

/** 界面图标共用同一种描边样式。 */
function Svg({ size = 18, className, children }: IconProps & { children: ReactNode }) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

export function PanelIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="3" y="4.5" width="18" height="15" rx="3" />
      <path d="M9.5 4.5v15" />
    </Svg>
  );
}

export function PlusIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 5.5v13M5.5 12h13" />
    </Svg>
  );
}

export function PaperclipIcon({ size = 16, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2.2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M5.6 11.9 11.7 5.8a4.6 4.6 0 0 1 6.5 6.5l-6.8 6.8a2.4 2.4 0 0 1-3.4-3.4l5.8-5.8" />
    </svg>
  );
}

export function ArchiveIcon(props: IconProps) {
  return <Svg {...props}><path d="M4 8h16v12H4zM3 4h18v4H3zM9 12h6" /></Svg>;
}

export function PinIcon({ filled = false, ...props }: IconProps & { filled?: boolean }) {
  return (
    <Svg {...props}>
      <path
        d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"
        fill={filled ? 'currentColor' : 'none'}
      />
    </Svg>
  );
}

export function SearchIcon(props: IconProps) {
  return <Svg {...props}><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 4.5 4.5" /></Svg>;
}

export function FilterIcon(props: IconProps) {
  return <Svg {...props}><path d="M4 5h16l-6 7v5l-4 2v-7Z" /></Svg>;
}

export function FileIcon(props: IconProps) {
  return <Svg {...props}>
    <path d="M13.5 3H6a1.5 1.5 0 0 0-1.5 1.5v15A1.5 1.5 0 0 0 6 21h12a1.5 1.5 0 0 0 1.5-1.5v-10Z" />
    <path d="M13.5 3v6.5h6M8.5 14h7M8.5 17h4" />
  </Svg>;
}

export function RefreshIcon(props: IconProps) {
  return <Svg {...props}><path d="M20 5v5h-5M19.5 9a8 8 0 1 0 .1 6" /></Svg>;
}

export function CloseIcon(props: IconProps) {
  return <Svg {...props}><path d="M5.5 5.5 18.5 18.5M18.5 5.5 5.5 18.5" /></Svg>;
}

export function CalendarIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="3.5" y="5" width="17" height="15.5" rx="2.5" />
      <path d="M8 3v4M16 3v4M3.5 9.5h17" />
    </Svg>
  );
}

export function CheckIcon(props: IconProps) {
  return <Svg {...props}><path d="m5 12 4.5 4.5L19 7" /></Svg>;
}

export function EditIcon(props: IconProps) {
  return <Svg {...props}><path d="m14.5 5.5 4 4M4 20l4.7-1 12-12a2.8 2.8 0 0 0-4-4l-12 12L4 20Z" /></Svg>;
}

export function UndoIcon(props: IconProps) {
  return <Svg {...props}><path d="m9 4-5 5 5 5M5 9h9a6 6 0 0 1 0 12" /></Svg>;
}

export function CommandsIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="3.5" y="4.5" width="17" height="15" rx="3" />
      <path d="M8 9.5l2.5 2.5L8 14.5M12.5 14.5H16" />
    </Svg>
  );
}

export function SettingsIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 7.5h7M15 7.5h5M4 16.5h5M13 16.5h7" />
      <circle cx="13" cy="7.5" r="2.2" />
      <circle cx="11" cy="16.5" r="2.2" />
    </Svg>
  );
}

export function InboxIcon(props: IconProps) {
  return <Svg {...props}>
    <path d="m3.5 13.5 3.2-8h10.6l3.2 8V18a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 18Z" />
    <path d="M4 13.5h4.5l1.5 3h4l1.5-3H20" />
  </Svg>;
}

export function ArrowUpIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 19V6M6 12l6-6 6 6" />
    </Svg>
  );
}

export function ArrowDownIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 5v13M6 12l6 6 6-6" />
    </Svg>
  );
}

export function GripIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <g strokeWidth={2.8}>
        <path d="M9 6h.01M9 12h.01M9 18h.01M15 6h.01M15 12h.01M15 18h.01" />
      </g>
    </Svg>
  );
}

export function MoreIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <g fill="currentColor" stroke="none">
        <circle cx="5.5" cy="12" r="1.5" />
        <circle cx="12" cy="12" r="1.5" />
        <circle cx="18.5" cy="12" r="1.5" />
      </g>
    </Svg>
  );
}

/** 纸飞机两翼沿中缝对折收起、方块沿同轴展开的发送/停止复合图标。 */
export function SendStopIcon({ busy }: { busy: boolean }) {
  return (
    <span className="send-stop-morph" data-busy={busy ? 'true' : 'false'} aria-hidden="true">
      <svg className="send-plane send-wing-top" viewBox="0 0 24 24" fill="currentColor" focusable="false">
        <path d="M3.15 10.1 20.1 3.4c.42-.17.85-.05 1.07.22L15.44 7.15 7.32 12.66l-4.12-1.24c-.7-.21-.75-1.04-.05-1.32Z" />
      </svg>
      <svg className="send-plane send-wing-bottom" viewBox="0 0 24 24" fill="currentColor" focusable="false">
        <path d="M21.17 3.62c.24.28.34.68.23 1.05l-4.28 15.16c-.22.8-.98 1.05-1.64.54l-4.02-3.11-2.48 2.31c-.37.34-.87.17-.91-.33l-.35-4.57L16 7.95Z" />
      </svg>
      <svg className="stop-square" viewBox="0 0 24 24" fill="currentColor" focusable="false">
        <rect x="3.5" y="3.5" width="17" height="17" rx="2.5" />
      </svg>
    </span>
  );
}

export function SparkleIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2Z" />
    </Svg>
  );
}

export function BellIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M6.5 9.5a5.5 5.5 0 0 1 11 0c0 4.5 1.8 6 2.5 6.5H4c.7-.5 2.5-2 2.5-6.5Z" />
      <path d="M10 19a2 2 0 0 0 4 0" />
    </Svg>
  );
}

export function ChevronDownIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m6 9 6 6 6-6" />
    </Svg>
  );
}

export function ChevronLeftIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m14.5 6-6 6 6 6" />
    </Svg>
  );
}

export function ChevronRightIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m9.5 6 6 6-6 6" />
    </Svg>
  );
}

export function DownloadIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19.5h14" />
    </Svg>
  );
}

/** 会话级记忆图标：极简弧线四芒星配小副星，与顶栏其他扁平几何图标保持统一描边规范。 */
export function MemoryIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M10.2 6Q10.2 12.8 17 12.8Q10.2 12.8 10.2 19.6Q10.2 12.8 3.4 12.8Q10.2 12.8 10.2 6Z" />
      <path d="M18.3 3.9v4.6M16 6.2h4.6" />
    </Svg>
  );
}
