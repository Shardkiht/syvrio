import { useEffect, useRef, useState } from 'react';
import {
  BellIcon,
  ChevronRightIcon,
  CommandsIcon,
  FileIcon,
  MemoryIcon,
  PanelIcon,
  SearchIcon,
  SettingsIcon,
  SparkleIcon,
} from '../../shared/Icons';
import { useT } from '../../shared/i18n';
import type { ThemeMode } from '../../shared/theme';
import {
  resolveSettingsSection,
  SETTINGS_SECTIONS,
  SettingsBody,
  type InitialSettingsSection,
  type SettingsSectionKey,
  type SettingsSharedProps,
} from '../../features/settings/SettingsBody';
import { MobilePageSheet } from './MobilePageSheet';

/** 一级菜单按 iOS 设置页习惯分成三组卡片，每组带简短眉标。 */
const SETTINGS_MENU_GROUPS: { label: string; sections: SettingsSectionKey[] }[] = [
  { label: 'General', sections: ['model', 'appearance', 'providers'] },
  { label: 'Capabilities', sections: ['search', 'remote', 'usage'] },
  { label: 'App', sections: ['shortcuts', 'about'] },
];

/** 图标方块的低饱和色相，仅用于区分条目类别。 */
type SettingsIconTone = 'accent' | 'violet' | 'blue' | 'teal' | 'emerald' | 'amber' | 'slate';

const SETTINGS_ROW_META: Record<
  SettingsSectionKey,
  { icon: typeof SparkleIcon; tone: SettingsIconTone }
> = {
  model: { icon: SparkleIcon, tone: 'accent' },
  appearance: { icon: PanelIcon, tone: 'violet' },
  providers: { icon: SettingsIcon, tone: 'blue' },
  search: { icon: SearchIcon, tone: 'teal' },
  remote: { icon: BellIcon, tone: 'emerald' },
  usage: { icon: FileIcon, tone: 'amber' },
  shortcuts: { icon: CommandsIcon, tone: 'slate' },
  about: { icon: MemoryIcon, tone: 'slate' },
};

const THEME_LABELS: Record<ThemeMode, string> = {
  auto: 'System',
  light: 'Light',
  dark: 'Dark',
};

/** 深链子区或带初始提示时直接进入二级页；普通打开停在分组菜单。 */
function resolveInitialActiveSection(
  initialSection: InitialSettingsSection | undefined,
  initialNotice: string,
  direct: boolean,
): SettingsSectionKey | null {
  if (direct || initialNotice) return resolveSettingsSection(initialSection);
  if (!initialSection || initialSection === 'model') return null;
  return resolveSettingsSection(initialSection);
}

/**
 * 移动端钻取式设置页：一级分组菜单与二级子页以原生 iOS 双层错位推入/弹出切换，
 * SettingsBody 保持常驻挂载以保留未提交草稿。
 */
export function MobileSettings({
  health,
  theme,
  onTheme,
  onClose,
  onChanged,
  initialSection,
  initialNotice = '',
  direct = false,
  shortcutOverrides,
  onShortcutsChange,
}: SettingsSharedProps & { direct?: boolean }): JSX.Element {
  const t = useT();
  const [activeSection, setActiveSection] = useState<SettingsSectionKey | null>(() => (
    resolveInitialActiveSection(initialSection, initialNotice, direct)
  ));
  const [exitingSection, setExitingSection] = useState<SettingsSectionKey | null>(null);
  const [navDirection, setNavDirection] = useState<'push' | 'pop' | undefined>(undefined);
  const exitTimerRef = useRef<number | null>(null);
  const detailPaneRef = useRef<HTMLDivElement | null>(null);
  const activeMeta = activeSection
    ? SETTINGS_SECTIONS.find(item => item.key === activeSection)
    : undefined;

  const clearExitTimer = () => {
    if (exitTimerRef.current !== null) {
      window.clearTimeout(exitTimerRef.current);
      exitTimerRef.current = null;
    }
  };

  useEffect(() => () => {
    if (exitTimerRef.current !== null) {
      window.clearTimeout(exitTimerRef.current);
      exitTimerRef.current = null;
    }
  }, []);

  const openSection = (key: SettingsSectionKey) => {
    clearExitTimer();
    setExitingSection(null);
    setNavDirection('push');
    setActiveSection(key);
    if (detailPaneRef.current) detailPaneRef.current.scrollTop = 0;
  };

  const goBack = () => {
    if (activeSection === null) return;
    setNavDirection('pop');
    const animate = typeof window !== 'undefined'
      && typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: no-preference)').matches;
    if (animate) {
      clearExitTimer();
      setExitingSection(activeSection);
      exitTimerRef.current = window.setTimeout(() => {
        exitTimerRef.current = null;
        setExitingSection(null);
      }, 320);
    } else {
      clearExitTimer();
      setExitingSection(null);
    }
    setActiveSection(null);
  };

  /** 每行右侧的次要摘要只展示当前生效值，没有动态值时留空。 */
  const describeSection = (key: SettingsSectionKey): string => {
    if (key === 'model') return health?.model || '';
    if (key === 'appearance') return t(THEME_LABELS[theme]);
    if (key === 'about') return health?.version ? `v${health.version}` : '';
    return '';
  };

  return (
    <MobilePageSheet
      title={activeMeta ? t(activeMeta.label) : t('Settings')}
      bodyClassName="m-settings-body"
      titleKey={activeSection ?? 'root'}
      navDirection={navDirection}
      onBack={activeSection !== null ? goBack : undefined}
      backLabel={activeSection !== null ? t('Settings') : undefined}
      onClose={onClose}
      testId="settings-overlay"
    >
      <div className="m-settings-stage" data-view={activeSection !== null ? 'detail' : 'menu'}>
        <div
          className="m-settings-pane m-settings-menu-pane"
          aria-hidden={activeSection !== null || undefined}
          ref={(node) => { node?.toggleAttribute('inert', activeSection !== null); }}
        >
          <nav className="m-settings-menu" aria-label={t('Settings sections')}>
            {SETTINGS_MENU_GROUPS.map(group => (
              <section className="m-settings-section" key={group.label}>
                <h2 className="m-settings-group-label">{t(group.label)}</h2>
                <div className="m-settings-group">
                  {group.sections.map((key) => {
                    const meta = SETTINGS_SECTIONS.find(item => item.key === key);
                    if (!meta) return null;
                    const { icon: Icon, tone } = SETTINGS_ROW_META[key];
                    const value = describeSection(key);
                    return (
                      <button
                        key={key}
                        type="button"
                        className="m-settings-row"
                        data-testid={`settings-tab-${key}`}
                        onClick={() => openSection(key)}
                      >
                        <span className="m-settings-icon" data-tone={tone} aria-hidden="true">
                          <Icon size={18} />
                        </span>
                        <span className="m-settings-row-title">{t(meta.label)}</span>
                        {value && <span className="m-settings-row-value">{value}</span>}
                        <ChevronRightIcon size={18} className="m-settings-row-chevron" />
                      </button>
                    );
                  })}
                </div>
              </section>
            ))}
          </nav>
        </div>
        <div
          className="m-settings-pane m-settings-detail-pane"
          aria-hidden={activeSection === null || undefined}
          ref={(node) => {
            detailPaneRef.current = node;
            node?.toggleAttribute('inert', activeSection === null);
          }}
          onTransitionEnd={(event) => {
            if (activeSection === null && event.target === event.currentTarget && event.propertyName === 'transform') {
              clearExitTimer();
              setExitingSection(null);
            }
          }}
        >
          <div className="m-settings-detail">
            <SettingsBody
              section={activeSection ?? exitingSection}
              selectedSection={activeSection}
              health={health}
              theme={theme}
              onTheme={onTheme}
              onChanged={onChanged}
              initialSection={initialSection}
              initialNotice={initialNotice}
              shortcutOverrides={shortcutOverrides}
              onShortcutsChange={onShortcutsChange}
            />
          </div>
        </div>
      </div>
    </MobilePageSheet>
  );
}