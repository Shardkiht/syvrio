import { useState } from 'react';
import { CommandDialog, moveOption } from '../commands/CommandUI';
import { useT } from '../../shared/i18n';
import { PanelCloseButton } from '../../shared/PanelButtons';
import {
  resolveSettingsSection,
  SETTINGS_SECTIONS,
  SettingsBody,
  type SettingsSectionKey,
  type SettingsSharedProps,
} from './SettingsBody';

/**
 * 网页设置面板对应 TUI 中的 /model、/think、/context 和 /setup。
 * 两端通过同一套应用层用例读写设置，面板只负责外壳与分区导航。
 */
export function SettingsPanel({
  health,
  theme,
  onTheme,
  onClose,
  onChanged,
  initialSection = 'model',
  initialNotice = '',
  shortcutOverrides = {},
  onShortcutsChange,
}: SettingsSharedProps) {
  const t = useT();
  const [selectedSection, setSection] = useState<SettingsSectionKey | null>(null);
  const section = selectedSection ?? resolveSettingsSection(initialSection);

  return (
    <CommandDialog title={t('Settings')} className="settings-dialog" overlayClass="fixed-panel-overlay"
      testId="settings-overlay" onClose={onClose} onKeyDown={event => {
        if (section === 'model' && event.altKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 's') {
          event.preventDefault();
          setSection('providers');
        } else if (event.target === event.currentTarget || (event.target as Element).closest('.model-choices, .setting-options')) {
          const choices = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(
            '.model-choices button:not(:disabled), .setting-options button:not(:disabled)',
          )).filter((button) => !button.closest('[data-collapsed="true"]'));
          moveOption(event, choices);
        }
      }}>
        <div className="settings-head">
          <h2 className="confirm-title">{t('Settings')}</h2>
          <PanelCloseButton onClick={onClose} aria-label={t('Close settings')} />
        </div>
        <div className="settings-layout">
          <nav className="settings-nav" aria-label={t('Settings sections')}>
            {SETTINGS_SECTIONS.map((item) => (
              <button
                key={item.key}
                type="button"
                className={section === item.key ? 'active' : ''}
                aria-current={section === item.key ? 'page' : undefined}
                data-testid={`settings-tab-${item.key}`}
                onClick={() => {
                  if (item.key !== section) setSection(item.key);
                }}
              >
                {t(item.label)}
              </button>
            ))}
          </nav>
          <div className="settings-content">
            <SettingsBody
              section={section}
              selectedSection={selectedSection}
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
    </CommandDialog>
  );
}