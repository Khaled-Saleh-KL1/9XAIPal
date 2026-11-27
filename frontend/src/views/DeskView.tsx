import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { m, useReducedMotion } from 'motion/react';
import { LogoMark } from '../components/LogoMark';
import { BetaBadge } from '../components/BetaBadge';
import { IconBack, IconPencil, IconPlus, IconTrash } from '../components/Icons';
import { UserMenuInline } from '../components/UserMenu';
import { NoteWall } from './NoteWall';
import { useScreenRegion } from '../keyboard/hooks';
import { PaperPicker } from './PaperPicker';
import { ShelfGroups } from '../components/ShelfGroups';
import { reloadModelCatalog } from '../components/ModelPicker';
import { StickyBoard } from './StickyBoard';
import { StudyChat, type PendingTurn } from './StudyChat';
import { createPacer } from '../lib/pacer';
import { Pressable, useFocusTrap, useTilt } from '../motion';
import { calm, gentle, playful, reducedMotionFade } from '../motion/springs';
import { useConfirm } from '../components/ConfirmDialog';
import {
  LIBRARY_SCOPE,
  askStudyStream,
  clearStudyChat,
  listStudyConversations,
  type ConversationSummary,
  createStudy,
  createSticky,
  deleteSticky,
  deleteStudy,
  getStudy,
  getStudyChat,
  listPapers,
  listStickies,
  listStudies,
  listModels,
  renameStudy,
  setStudyPapers,
  updateSticky,
  type ModelCatalog,
  type PaperMeta,
  type Sticky,
  type StickyColor,
  type Study,
  type StudyPaper,
  type StudyTurn,
} from '../api';
import { KeyboardButton } from '../keyboard/KeyboardButton';

/**
 * The desk: a place to work on papers without opening them.
 *
 * Two pages, because there are two kinds of thought here:
 *
 *   'study': a scope, its chat, and the notes belonging to that conversation
 *   'notes': the universal board, what outlived the question that produced it
 *
 * ⚠ **Chat notes are scoped to the conversation, not to papers.** Switching
 * study switches the board. A note that should follow the reader everywhere
 * goes on the universal board instead: either of them can put it there, and
 * the assistant can pin to both from any chat.
 *
 * ⚠ **The assistant writes and edits notes; only the reader deletes one.** That
 * is structural, not a rule the model is asked to keep: there is no delete tool
 * and `study_agent` does not import the repository's delete.
 */

let clientSeq = 0;

type NotePatch = { body?: string; color?: StickyColor; pinned?: boolean };
type Board = 'chat' | 'universal';

export function DeskView({
  initialScope,
  page,
  onPageChange,
  onBack,
  onOpenPaper,
}: {
  /** Study id, or `library`. */
  initialScope?: string | null;
  /** Which of the desk's two pages is showing. */
  page: 'study' | 'notes';
  onPageChange: (page: 'study' | 'notes') => void;
  onBack: () => void;
  /** Open a paper in the reader, optionally at a block. */
  onOpenPaper: (documentId: string, sequenceId?: number) => void;
}) {
  const confirm = useConfirm();
  // One region per desk page. A different ref object per page makes the hook
  // re-register when the page flips, since the element itself is swapped.
  const wallRef = useRef<HTMLElement>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  useScreenRegion('desk', page === 'notes' ? wallRef : gridRef);
  const reducedMotion = useReducedMotion();
  const [mobileLayout, setMobileLayout] = useState(
    () => typeof window !== 'undefined' && Boolean(window.matchMedia?.('(max-width: 820px)').matches),
  );
  const [narrowLayout, setNarrowLayout] = useState(
    () => typeof window !== 'undefined' && (window.matchMedia?.('(max-width: 1180px)').matches ?? window.innerWidth <= 1180),
  );
  const [studies, setStudies] = useState<Study[]>([]);
  const [scope, setScope] = useState<string>(initialScope || LIBRARY_SCOPE);
  const [study, setStudy] = useState<Study | null>(null);
  const [papers, setPapers] = useState<StudyPaper[]>([]);
  const [turns, setTurns] = useState<StudyTurn[]>([]);
  // ── Several conversations per scope ("Chats · N", as the book reader has) ──
  // `conversationId` is the one on screen; null means "a fresh one starts
  // with the next question". The list is the scope's history, most recent
  // first, refreshed after every answer and every delete.
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingTurn | null>(null);
  const [chatNotes, setChatNotes] = useState<Sticky[]>([]);
  const [wallNotes, setWallNotes] = useState<Sticky[]>([]);
  const [library, setLibrary] = useState<PaperMeta[]>([]);
  const [picking, setPicking] = useState(false);
  const pickerOpenerRef = useRef<HTMLButtonElement>(null);
  const chatBoardOpenerRef = useRef<HTMLButtonElement>(null);
  const chatBoardDrawerRef = useRef<HTMLElement>(null);
  const [renaming, setRenaming] = useState(false);
  /** A study just created, whose rename box opens once it has loaded. */
  const [pendingRename, setPendingRename] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [model, setModel] = useState<string>(
    () => { try { return localStorage.getItem('pal:model') || ''; } catch { return ''; } },
  );
  const refreshModelCatalog = useCallback(async () => {
    try {
      await reloadModelCatalog(listModels, setCatalog, setModel);
    } catch {
      // Keep the last-known catalog if the refresh is temporarily unavailable.
    }
  }, []);

  /**
   * Whether the chat's note strip is folded away.
   *
   * Remembered across sessions: a reader who hid it wants it hidden tomorrow,
   * and re-showing it every visit is the kind of small tax that makes a surface
   * feel like it is not listening.
   */
  const [boardHidden, setBoardHidden] = useState<boolean>(() => {
    try { return localStorage.getItem('pal:deskBoardHidden') === '1'; } catch { return false; }
  });
  /**
   * Below 820px the rail (scope/paper picker) is hidden by CSS to give the
   * chat room to breathe: see `.desk-grid` in index.css. With nothing to
   * bring it back, "Whole library" / "In this study" simply stop existing on
   * a phone. This opens it as a slide-over instead.
   */
  const [railOpenMobile, setRailOpenMobile] = useState(false);
  const [chatBoardOpen, setChatBoardOpen] = useState(false);

  useEffect(() => {
    const media = window.matchMedia?.('(max-width: 820px)');
    if (!media) return;
    const update = () => setMobileLayout(media.matches);
    update();
    media.addEventListener?.('change', update);
    return () => media.removeEventListener?.('change', update);
  }, []);
  useEffect(() => {
    const media = window.matchMedia?.('(max-width: 1180px)');
    if (!media) return;
    const update = () => setNarrowLayout(media.matches);
    update();
    media.addEventListener?.('change', update);
    return () => media.removeEventListener?.('change', update);
  }, []);
  const closeChatBoard = useCallback(() => setChatBoardOpen(false), []);
  const handleChatBoardKeyDown = useFocusTrap({
    active: narrowLayout && chatBoardOpen,
    containerRef: chatBoardDrawerRef,
    returnFocusRef: chatBoardOpenerRef,
    onEscape: closeChatBoard,
  });
  const toggleBoard = useCallback(() => {
    setBoardHidden((v) => {
      const next = !v;
      try { localStorage.setItem('pal:deskBoardHidden', next ? '1' : '0'); } catch { /* blocked */ }
      return next;
    });
  }, []);

  const chooseModel = useCallback((name: string) => {
    setModel(name);
    try { localStorage.setItem('pal:model', name); } catch { /* storage blocked */ }
  }, []);

  const isLibrary = scope === LIBRARY_SCOPE;

  // ── Load ─────────────────────────────────────────────────────────────────
  const refreshStudies = useCallback(async () => {
    try { setStudies(await listStudies()); } catch { /* surfaced by the scope load */ }
  }, []);

  useEffect(() => { void refreshStudies(); }, [refreshStudies]);
  useEffect(() => { listPapers().then(setLibrary).catch(() => {}); }, []);
  useEffect(() => { void refreshModelCatalog(); }, [refreshModelCatalog]);

  // Scope switch: the chat, its papers, and its notes all follow.
  useEffect(() => {
    let alive = true;
    setPending(null);
    (async () => {
      try {
        const [detail, chat, notes, convs] = await Promise.all([
          getStudy(scope),
          getStudyChat(scope),
          listStickies('chat', scope),
          listStudyConversations(scope),
        ]);
        if (!alive) return;
        setStudy(detail.study);
        setPapers(detail.papers);
        setTurns(chat.turns);
        setConversationId(chat.conversation_id);
        setConversations(convs);
        setChatNotes(notes);
      } catch (e) {
        if (!alive) return;
        setNotice((e as Error).message || 'Could not load that scope');
        // A study deleted in another tab must not strand the page.
        if (scope !== LIBRARY_SCOPE) setScope(LIBRARY_SCOPE);
      }
    })();
    return () => { alive = false; };
  }, [scope]);

  useEffect(() => {
    if (pendingRename && study?.id === pendingRename) {
      setRenaming(true);
      setPendingRename(null);
    }
  }, [pendingRename, study]);

  const refreshChatNotes = useCallback(async () => {
    try { setChatNotes(await listStickies('chat', scope)); } catch { /* keeps the last */ }
  }, [scope]);

  const refreshWall = useCallback(async () => {
    try { setWallNotes(await listStickies('universal')); } catch { /* keeps the last */ }
  }, []);

  useEffect(() => { void refreshWall(); }, [refreshWall]);

  // ⚠ Which study is on screen right now, readable from inside a stream that
  // started under a different one. An answer takes tens of seconds and the
  // reader is free to switch studies while it runs; `ask` closes over the
  // scope it began with, so its final `setTurns(await getStudyChat(scope))`
  // would drop the OLD study's whole conversation into the study now being
  // displayed. The scope-switch effect below already guards its own fetches
  // with `alive` — this is the same guard for the one that outlives it.
  const scopeRef = useRef(scope);
  useEffect(() => { scopeRef.current = scope; }, [scope]);

  // ── Asking ───────────────────────────────────────────────────────────────
  const ask = useCallback(
    async (question: string) => {
      const draft: PendingTurn = {
        clientId: `p-${++clientSeq}`,
        question,
        answer: '',
        status: null,
        steps: [],
        error: null,
        notice: null,
        verifying: false,
      };
      setPending(draft);
      const patch = (fn: (p: PendingTurn) => PendingTurn) =>
        setPending((p) => (p && p.clientId === draft.clientId ? fn(p) : p));

      // Tokens arrive in bursts; the pacer paints them at a readable rate.
      const pacer = createPacer((revealed) =>
        patch((p) => ({ ...p, answer: revealed, status: null })),
      );

      let wrote = false;
      let cid = conversationId;
      try {
        await askStudyStream(
          scope,
          question,
          {
            // A fresh conversation gets its id from the server on the first
            // turn; remember it so the next question continues it.
            onCreated: (id) => { cid = id; if (scopeRef.current === scope) setConversationId(id); },
            onStatus: (message) => patch((p) => ({ ...p, status: message })),
            onNotice: (message) => {
              patch((p) => ({ ...p, notice: message }));
              void refreshModelCatalog();
            },
            // ⚠ Upsert by id, and clear the status: every call arrives twice,
            // running then done, and once a fetch is on screen the trail IS the
            // activity indicator.
            onStep: (step) => {
              if (step.tool === 'NOTE' && step.state === 'done') wrote = true;
              patch((p) => ({
                ...p,
                status: null,
                steps: p.steps.some((s) => s.id === step.id)
                  ? p.steps.map((s) => (s.id === step.id ? step : s))
                  : [...p.steps, step],
              }));
            },
            onToken: (text) => pacer.push(text),
            onReplace: () => pacer.reset(),
            onVerifying: () => patch((p) => ({ ...p, verifying: true })),
          },
          model,
          undefined,
          { id: conversationId, fresh: conversationId === null },
        );
        await pacer.finish();
        if (scopeRef.current !== scope) return; // reader moved on; this is another study's chat now
        // Refetch rather than splicing: the server owns the turn's final shape
        // (citations resolved against the study's current membership).
        const [chat, convs] = await Promise.all([getStudyChat(scope, cid), listStudyConversations(scope)]);
        setTurns(chat.turns);
        setConversations(convs);
        setPending(null);
      } catch (e) {
        pacer.cancel();
        if (scopeRef.current !== scope) return;
        patch((p) => ({ ...p, error: (e as Error).message || 'Could not answer that.' }));
      } finally {
        // The agent may have pinned something. One answer can reach both
        // boards, so both are refreshed, and only when it actually wrote,
        // because a refresh per question would fight an open editor.
        if (wrote) {
          // refreshChatNotes is bound to the scope this ask started in, so it
          // is skipped once the reader has moved on — it would otherwise put
          // the old study's chat board beside the new study. The wall is
          // scope-free ('universal'), so it always refreshes.
          if (scopeRef.current === scope) void refreshChatNotes();
          void refreshWall();
        }
      }
    },
    [scope, model, conversationId, refreshChatNotes, refreshWall, refreshModelCatalog],
  );

  /** Open one of the scope's past conversations. */
  const selectConversation = useCallback(
    async (id: string) => {
      if (id === conversationId) return;
      setPending(null);
      try {
        const chat = await getStudyChat(scope, id);
        if (scopeRef.current !== scope) return;
        setTurns(chat.turns);
        setConversationId(chat.conversation_id);
      } catch (e) {
        setNotice((e as Error).message || 'Could not open that chat');
      }
    },
    [scope, conversationId],
  );

  /** A clean slate: the next question starts a new conversation. */
  const startNewChat = useCallback(() => {
    setPending(null);
    setTurns([]);
    setConversationId(null);
  }, []);

  const retry = useCallback(() => {
    const q = pending?.question;
    if (q) void ask(q);
  }, [pending, ask]);

  // Deletes the conversation on screen only — the scope's other chats stay
  // — then shows the most recent remaining one, or a clean slate.
  const clearChat = useCallback(async () => {
    if (!conversationId) return;
    const ok = await confirm({
      title: 'Delete this chat?',
      body: conversations.length > 1
        ? `Only this conversation goes; the scope's other ${conversations.length - 1} stay, and so do its notes and papers.`
        : 'Its notes and papers stay.',
      confirmLabel: 'Delete',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await clearStudyChat(scope, conversationId);
      const remaining = conversations.filter((c) => c.conversation_id !== conversationId);
      setConversations(remaining);
      if (remaining.length > 0) {
        const chat = await getStudyChat(scope, remaining[0].conversation_id);
        if (scopeRef.current !== scope) return;
        setTurns(chat.turns);
        setConversationId(chat.conversation_id);
      } else {
        setTurns([]);
        setConversationId(null);
      }
    } catch (e) {
      setNotice((e as Error).message || 'Could not delete the chat');
    }
  }, [scope, confirm, conversationId, conversations]);

  // ── Studies ──────────────────────────────────────────────────────────────
  const newStudy = useCallback(async () => {
    try {
      const created = await createStudy('Untitled study');
      await refreshStudies();
      setScope(created.id);
      onPageChange('study');
      // Deferred until the scope effect has loaded the new study, so the
      // rename input seeds from the right name. The key above makes this
      // belt-and-braces rather than load-bearing, and both are cheap.
      setPendingRename(created.id);
    } catch (e) {
      setNotice((e as Error).message || 'Could not create the study');
    }
  }, [refreshStudies, onPageChange]);

  const commitRename = useCallback(
    async (name: string) => {
      setRenaming(false);
      const clean = name.trim();
      if (!study || isLibrary || !clean || clean === study.name) return;
      setStudy({ ...study, name: clean });
      try {
        await renameStudy(scope, clean);
        await refreshStudies();
      } catch (e) {
        setNotice((e as Error).message || 'Rename failed');
      }
    },
    [study, isLibrary, scope, refreshStudies],
  );

  const removeStudy = useCallback(async () => {
    if (isLibrary || !study) return;
    const ok = await confirm({
      title: `Delete "${study.name}"?`,
      body:
        'Its chat goes with it. The papers stay in your library, and its notes ' +
        'move to the universal board. Only you delete a note.',
      confirmLabel: 'Delete',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await deleteStudy(scope);
      setScope(LIBRARY_SCOPE);
      await Promise.all([refreshStudies(), refreshWall()]);
    } catch (e) {
      setNotice((e as Error).message || 'Delete failed');
    }
  }, [isLibrary, study, scope, refreshStudies, refreshWall, confirm]);

  const applyPapers = useCallback(
    async (documentIds: string[]) => {
      setPicking(false);
      if (isLibrary) return;
      try {
        setPapers(await setStudyPapers(scope, documentIds));
        await refreshStudies();
      } catch (e) {
        setNotice((e as Error).message || 'Could not update the study');
      }
    },
    [isLibrary, scope, refreshStudies],
  );

  // ── Notes ────────────────────────────────────────────────────────────────
  const addNote = useCallback(
    async (board: Board) => {
      try {
        const created = await createSticky(
          board === 'chat' ? { body: '', board, scope } : { body: '', board },
        );
        if (board === 'chat') setChatNotes((prev) => [created, ...prev]);
        else setWallNotes((prev) => [created, ...prev]);
      } catch (e) {
        setNotice((e as Error).message || 'Could not add the note');
      }
    },
    [scope],
  );

  const saveNote = useCallback(
    async (board: Board, id: string, patch: NotePatch) => {
      const set = board === 'chat' ? setChatNotes : setWallNotes;
      // Roll back only THIS note, never the whole board. The previous version
      // restored the entire array as it was when the save started, so a note
      // added — or another note saved — while the request was in flight was
      // silently thrown away when that request happened to fail.
      const original = (board === 'chat' ? chatNotes : wallNotes).find((n) => n.id === id);
      set((prev) => prev.map((n) => (n.id === id ? ({ ...n, ...patch } as Sticky) : n)));
      try {
        const saved = await updateSticky(id, patch);
        set((prev) => prev.map((n) => (n.id === id ? saved : n)));
      } catch (e) {
        if (original) set((prev) => prev.map((n) => (n.id === id ? original : n)));
        setNotice((e as Error).message || 'Could not save the note');
      }
    },
    [chatNotes, wallNotes],
  );

  const removeNote = useCallback(
    async (board: Board, id: string) => {
      const set = board === 'chat' ? setChatNotes : setWallNotes;
      // Same one-note rollback as saveNote: put back exactly the note whose
      // delete failed, at the position it came from, and leave everything
      // else on the board alone.
      const list = board === 'chat' ? chatNotes : wallNotes;
      const index = list.findIndex((n) => n.id === id);
      const original = index === -1 ? undefined : list[index];
      set((prev) => prev.filter((n) => n.id !== id));
      try {
        await deleteSticky(id);
      } catch (e) {
        if (original) {
          set((prev) => {
            if (prev.some((n) => n.id === id)) return prev;
            const next = prev.slice();
            next.splice(Math.min(index, next.length), 0, original);
            return next;
          });
        }
        setNotice((e as Error).message || 'Could not delete the note');
      }
    },
    [chatNotes, wallNotes],
  );

  const scopeName = study?.name || 'Whole library';

  // The study endpoint returns papers as (id, title, P-number); which shelf
  // each is on lives on the library row, so join the two here.
  const railItems = useMemo(() => {
    const byId = new Map(library.map((m) => [m.id, m]));
    return papers.map((p) => {
      const m = byId.get(p.id);
      return { ...p, doc_kind: m?.doc_kind ?? null, done_at: m?.done_at ?? null, done_folder: m?.done_folder ?? null };
    });
  }, [papers, library]);

  return (
    <div className="desk">
      <header className="desk-bar">
        <button className="reader-back" onClick={onBack}>
          <IconBack className="w-3.5 h-3.5" />
          <span>Library</span>
        </button>
        <span className="reader-sep" />
        <LogoMark />
        <span className="desk-bar-title">Desk</span>
        <BetaBadge />

        <button
          type="button"
          className="desk-rail-toggle"
          onClick={() => { setChatBoardOpen(false); setRailOpenMobile(true); }}
          title="Studies and papers"
        >
          Papers
        </button>

        {page === 'study' && narrowLayout && (
          <button
            ref={chatBoardOpenerRef}
            type="button"
            className="desk-board-toggle"
            aria-controls={chatBoardOpen ? 'chat-notes-drawer' : undefined}
            aria-expanded={chatBoardOpen}
            onClick={() => {
              setRailOpenMobile(false);
              setChatBoardOpen((open) => !open);
            }}
          >
            Chat notes
          </button>
        )}

        <nav className="desk-tabs">
          <button
            type="button"
            className={`desk-tab${page === 'study' ? ' is-on' : ''}`}
            onClick={() => onPageChange('study')}
          >
            Studies
          </button>
          <button
            type="button"
            className={`desk-tab${page === 'notes' ? ' is-on' : ''}`}
            onClick={() => { setChatBoardOpen(false); onPageChange('notes'); }}
          >
            Notes
            {wallNotes.length > 0 && <span className="marg-badge">{wallNotes.length}</span>}
          </button>
        </nav>

        <span className="desk-bar-sub">
          {page === 'study'
            ? 'read across papers without opening them'
            : 'notes that outlived the question'}
        </span>
        <div style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 8 }}>
          <KeyboardButton />
          <UserMenuInline />
        </div>
      </header>

      {notice && (
        <div className="lib-notice desk-notice">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss">×</button>
        </div>
      )}

      {page === 'notes' ? (
        <NoteWall
          notes={wallNotes}
          onCreate={() => void addNote('universal')}
          onSave={(id, patch) => void saveNote('universal', id, patch)}
          onDelete={(id) => void removeNote('universal', id)}
          ref={wallRef}
        />
      ) : (
        <div ref={gridRef} tabIndex={-1} className={`desk-grid${boardHidden ? ' is-board-hidden' : ''}`}>
          {/* Only does anything below 820px (see .rail-backdrop): closes the
              slide-over on an outside tap, same as tapping a scope does. */}
          <m.div
            className={`rail-backdrop${mobileLayout ? ' is-mobile-layer' : ''}${railOpenMobile ? ' is-on' : ''}`}
            initial={false}
            animate={mobileLayout ? { opacity: railOpenMobile ? 1 : 0 } : { opacity: 0 }}
            transition={reducedMotion ? reducedMotionFade : calm}
            aria-hidden={!mobileLayout || !railOpenMobile}
            inert={!mobileLayout || !railOpenMobile}
            style={{
              display: mobileLayout ? 'block' : 'none',
              pointerEvents: mobileLayout && railOpenMobile ? 'auto' : 'none',
            }}
            onClick={() => setRailOpenMobile(false)}
          />
          {/* ── Scopes ── */}
          <m.nav
            className={`rail thin-scroll${mobileLayout ? ' is-mobile-layer' : ''}`}
            initial={false}
            animate={mobileLayout
              ? reducedMotion
                ? { opacity: railOpenMobile ? 1 : 0 }
                : { x: railOpenMobile ? 0 : '-100%', opacity: railOpenMobile ? 1 : 0 }
              : { x: 0, opacity: 1 }}
            transition={reducedMotion ? reducedMotionFade : gentle}
            aria-hidden={mobileLayout && !railOpenMobile}
            inert={mobileLayout && !railOpenMobile}
            style={mobileLayout ? {
              display: 'flex',
              flexDirection: 'column',
              position: 'fixed',
              top: 52,
              bottom: 0,
              left: 0,
              width: '82vw',
              maxWidth: 320,
              zIndex: 45,
              pointerEvents: railOpenMobile ? 'auto' : 'none',
              x: reducedMotion ? 0 : undefined,
            } : undefined}
          >
            <div className="rail-head">
              <h2>Studies</h2>
              <button type="button" className="board-add" onClick={newStudy} title="New study">
                <IconPlus className="w-3 h-3" />
              </button>
            </div>

            <button
              type="button"
              className={`rail-row${isLibrary ? ' is-on' : ''}`}
              onClick={() => { setScope(LIBRARY_SCOPE); setRailOpenMobile(false); }}
            >
              <span className="rail-row-name">Whole library</span>
              <span className="rail-row-count">{library.length}</span>
            </button>

            {studies.map((s) => (
              <StudyRailRow
                key={s.id}
                study={s}
                active={scope === s.id}
                onSelect={() => { setScope(s.id); setRailOpenMobile(false); }}
              />
            ))}

            <div className="rail-head rail-head-papers">
              <h2>{isLibrary ? 'Every paper' : 'In this study'}</h2>
              {!isLibrary && (
                <button
                  ref={pickerOpenerRef}
                  type="button"
                  className="rail-choose"
                  onClick={() => setPicking(true)}
                  title="Choose which papers this study holds"
                >
                  Choose…
                </button>
              )}
            </div>

            {papers.length === 0 && (
              <p className="marg-hint rail-hint">
                {isLibrary ? 'No finished papers yet.' : 'Empty. Use “Choose…” to pick some.'}
              </p>
            )}

            {/* Shelved like a file tree — Books / Research / Articles / Done,
                with the Done shelf's folders inside it — each collapsible, so
                a long library folds down to what is in play. The P-numbers
                are unchanged: they are the study's citation order, not the
                display order. */}
            <ShelfGroups
              items={railItems}
              className="rail-shelves"
              renderItem={(p) => (
                <div className="rail-paper">
                  <button
                    type="button"
                    className="rail-paper-open"
                    onClick={() => onOpenPaper(p.id)}
                    title="Open in the reader"
                  >
                    <span className="rail-paper-num">P{p.paper}</span>
                    <span className="rail-paper-name">{p.title}</span>
                  </button>
                </div>
              )}
            />

            {!isLibrary && papers.length > 0 && (
              <p className="marg-hint rail-hint rail-order-hint">
                P1, P2… is how answers cite them. Reorder in “Choose…”.
              </p>
            )}

            {!isLibrary && study && (
              <div className="rail-actions">
                {renaming ? (
                  /* ⚠ Keyed on the study id. StudyNameInput seeds its draft from
                     `initial` on mount only, and "create then rename" sets
                     renaming before the new study has loaded, so without the
                     key the input opens holding the PREVIOUS study's name and
                     commits it on blur. That is how three studies all ended up
                     called "Whole library". */
                  <StudyNameInput key={study.id} initial={study.name} onCommit={commitRename} />
                ) : (
                  <button type="button" onClick={() => setRenaming(true)}>
                    <IconPencil className="w-3 h-3" /> Rename
                  </button>
                )}
                <button type="button" className="is-danger" onClick={removeStudy}>
                  <IconTrash className="w-3 h-3" /> Delete
                </button>
              </div>
            )}
          </m.nav>

          <StudyChat
            scopeName={scopeName}
            papers={papers}
            turns={turns}
            pending={pending}
            onAsk={ask}
            onRetry={retry}
            onClear={clearChat}
            conversations={conversations}
            conversationId={conversationId}
            onSelectConversation={(id) => void selectConversation(id)}
            onNewChat={startNewChat}
            onOpenPaper={(documentId, sequenceId) => onOpenPaper(documentId, sequenceId)}
            catalog={catalog}
            model={model}
            onModelChange={chooseModel}
          />

          {narrowLayout ? (
            chatBoardOpen && (
              <>
                <button
                  type="button"
                  className="chat-notes-backdrop"
                  aria-label="Close chat notes backdrop"
                  tabIndex={-1}
                  onClick={closeChatBoard}
                />
                <aside
                  ref={chatBoardDrawerRef}
                  id="chat-notes-drawer"
                  className="chat-notes-drawer"
                  role="dialog"
                  aria-modal="true"
                  aria-labelledby="chat-notes-drawer-title"
                  tabIndex={-1}
                  onKeyDown={handleChatBoardKeyDown}
                >
                  <div className="chat-notes-drawer-header">
                    <h2 id="chat-notes-drawer-title">Chat notes</h2>
                    <button type="button" className="chat-notes-drawer-close" aria-label="Close chat notes" onClick={closeChatBoard}>
                      ×
                    </button>
                  </div>
                  <StickyBoard
                    notes={chatNotes}
                    scopeName={scopeName}
                    collapsed={boardHidden}
                    onToggle={toggleBoard}
                    onCreate={() => void addNote('chat')}
                    onSave={(id, patch) => void saveNote('chat', id, patch)}
                    onDelete={(id) => void removeNote('chat', id)}
                  />
                </aside>
              </>
            )
          ) : (
            <StickyBoard
              notes={chatNotes}
              scopeName={scopeName}
              collapsed={boardHidden}
              onToggle={toggleBoard}
              onCreate={() => void addNote('chat')}
              onSave={(id, patch) => void saveNote('chat', id, patch)}
              onDelete={(id) => void removeNote('chat', id)}
            />
          )}
        </div>
      )}

      <PaperPicker
        open={picking && !isLibrary}
        library={library}
        chosen={papers}
        onApply={(ids) => void applyPapers(ids)}
        onClose={() => setPicking(false)}
        returnFocusRef={pickerOpenerRef}
      />
    </div>
  );
}

function StudyRailRow({
  study,
  active,
  onSelect,
}: {
  study: Study;
  active: boolean;
  onSelect: () => void;
}) {
  const tilt = useTilt<HTMLButtonElement>(6);
  const reducedMotion = useReducedMotion();

  return (
    <Pressable
      ref={tilt.ref}
      data-testid="study-rail-row"
      data-study-id={study.id}
      type="button"
      className={`rail-row${active ? ' is-on' : ''}`}
      onClick={onSelect}
      onPointerMove={tilt.onPointerMove}
      onPointerLeave={tilt.onPointerLeave}
      style={reducedMotion ? undefined : tilt.style}
    >
      {active && (reducedMotion ? (
        <span className="rail-row-indicator" data-testid="active-study-indicator" aria-hidden="true" />
      ) : (
        <m.span
          layoutId="active-study-indicator"
          data-testid="active-study-indicator"
          className="rail-row-indicator"
          aria-hidden="true"
          transition={playful}
        />
      ))}
      <span className="rail-row-name">{study.name}</span>
      <span className="rail-row-count">{study.paper_count}</span>
    </Pressable>
  );
}

function StudyNameInput({
  initial,
  onCommit,
}: {
  initial: string;
  onCommit: (name: string) => void;
}) {
  const [draft, setDraft] = useState(initial);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { ref.current?.focus(); ref.current?.select(); }, []);
  return (
    <input
      dir="auto"
      ref={ref}
      className="rail-rename"
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => onCommit(draft)}
      onKeyDown={(e) => {
        if (e.key === 'Enter') { e.preventDefault(); onCommit(draft); }
        if (e.key === 'Escape') { e.preventDefault(); onCommit(initial); }
      }}
      aria-label="Study name"
    />
  );
}
