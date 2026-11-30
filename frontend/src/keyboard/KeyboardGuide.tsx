import { useEffect, useState } from 'react';
import { Sheet } from '../motion';
import { CATALOG, SCOPE_LABELS, type CatalogEntry, type Scope } from './catalog';
import { closeGuide, guideOpener, openGuide, useGuideOpen } from './guide';
import { getScreen, registeredIds } from './registry';
import { useRegistryVersion, useShortcut } from './hooks';

const TITLE_ID = 'kbd-guide-title';
const ENTRIES = CATALOG as readonly CatalogEntry[];

function Section({ scope, entries }: { scope: Scope; entries: readonly CatalogEntry[] }) {
  return (
    <section className="kbd-guide-section">
      <h3 className="kbd-guide-heading">{SCOPE_LABELS[scope]}</h3>
      <dl className="kbd-guide-list">
        {entries.map((e) => (
          <div className="kbd-guide-row" key={e.id}>
            <dt><kbd>{e.keys}</kbd></dt>
            <dd>{e.description}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

export function KeyboardGuide() {
  useRegistryVersion();
  const [all, setAll] = useState(false);
  const screen = getScreen();
  const inScope = (scope: Scope) => ENTRIES.filter((e) => e.scope === scope);
  const globals = inScope('global');
  let screenEntries: CatalogEntry[] = [];
  if (screen) {
    const registered = registeredIds(screen) as string[];
    screenEntries = inScope(screen).filter((e) => e.kind === 'howto' || registered.includes(e.id));
  }
  const scopes = (Object.keys(SCOPE_LABELS) as Scope[]).filter((s) => s !== 'global');

  return (
    <div className="kbd-guide">
      <div className="kbd-guide-head">
        <h2 id={TITLE_ID} className="kbd-guide-title">Keyboard controls</h2>
        <button type="button" className="kbd-guide-close" aria-label="Close" onClick={closeGuide}>Esc</button>
      </div>
      <Section scope="global" entries={globals} />
      {all
        ? scopes.map((s) => {
            const entries = inScope(s);
            return entries.length ? <Section key={s} scope={s} entries={entries} /> : null;
          })
        : screen && screenEntries.length > 0 && <Section scope={screen} entries={screenEntries} />}
      <button type="button" className="kbd-guide-toggle" onClick={() => setAll((v) => !v)}>
        {all ? 'Show this screen only' : 'Show all screens'}
      </button>
    </div>
  );
}

export function KeyboardGuideHost() {
  const open = useGuideOpen();
  useShortcut('global.guide', openGuide);
  useEffect(() => {
    window.addEventListener('hashchange', closeGuide);
    return () => window.removeEventListener('hashchange', closeGuide);
  }, []);
  return (
    <Sheet open={open} onClose={closeGuide} labelledBy={TITLE_ID} returnFocusRef={guideOpener} panelClassName="kbd-guide-panel">
      <KeyboardGuide />
    </Sheet>
  );
}
