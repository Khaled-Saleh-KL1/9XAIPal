import { useEffect, useRef, useState } from 'react';
import { focusAfterRemoval } from '../keyboard/focus';
import { m, useReducedMotion } from 'motion/react';
import ReactMarkdown from 'react-markdown';
import { MARKDOWN_REMARK, MARKDOWN_REHYPE , MARKDOWN_COMPONENTS } from '../lib/markdown';
import { maskIncompleteMath } from '../lib/pacer';
import { useAutoGrowTextarea } from '../lib/useAutoGrowTextarea';
import {
  CardEyebrow,
  CardGrip,
  Collapsible,
  useCardDrag,
  type CardDrag,
} from './NoteChrome';
import { Reasoning } from './AgentTrail';
import { EvidencePanel } from './EvidencePanel';
import { citeChips, usePageMap } from '../lib/pageMap';
import type { AgentStep, PaperNote } from '../api';
import { textDirection } from '../lib/documentDirection';
import { playful, reducedMotionFade } from '../motion';
import { StreamingCaret } from './StreamingCaret';
import { AnswerViewport } from '../components/AnswerViewport';

/**
 * A margin note: one question, its answer, and any follow-ups, rendered as a
 * card in the gutter beside the passage it is about.
 */

/** A note being generated right now, not yet a complete row. */
export interface PendingNote {
  clientId: string;
  noteId: string | null;
  anchorSequenceId: number;
  anchorKind: string;
  quote: string | null;
  /**
   * The anchor's image, when it has one (figure, equation crop, table crop).
   *
   * ⚠ Carried here only so a retry can send it again. The prompt for those
   * kinds tells the model to trust the attached crop over the transcription,
   * so retrying without it asks the model to trust an image that is not there.
   */
  imageUrl: string | null;
  question: string;
  answer: string;
  status: string | null;
  notice?: string | null;
  /** Tool calls so far, upserted by id as `running` then `done` events land. */
  steps: AgentStep[];
  error: string | null;
  /** The answer is complete; the evidence check is running (see api.ts). */
  verifying: boolean;
  parentNoteId: string | null;
  /** Which surface renders this card: the gutter, or the assistant panel. */
  scope: 'anchor' | 'document';
  marginSide: 'left' | 'right';
  /** The model this note was asked with, shown while it streams. */
  model: string | null;
}

export interface NoteGroup {
  /** The root note; follow-ups chain beneath it in one card. */
  root: PaperNote;
  replies: PaperNote[];
}

/**
 * Study state for a card sitting face-up in a deck.
 *
 * `revealed` false means show the prompt only: the question and what it was
 * asked about, so the deck can be used to test recall rather than reread.
 */
export interface StudyState {
  revealed: boolean;
  onReveal: () => void;
}

/**
 * Which model produced this answer.
 *
 * Shown on every answer, not just when several models are in play: the whole
 * point of the picker is comparing two notes asking the same thing, and that
 * comparison is only readable if each card says who spoke.
 */
function ModelTag({ name }: { name: string | null }) {
  if (!name) return null;
  return <span className="note-model" title={`Answered by ${name}`}>{name}</span>;
}

function Answer({ text, streaming = false }: { text: string; streaming?: boolean }) {
  return (
    <div className="note-answer">
      <AnswerViewport streaming={streaming} dir={textDirection(text) ?? 'auto'}>
        <ReactMarkdown remarkPlugins={MARKDOWN_REMARK} rehypePlugins={MARKDOWN_REHYPE} components={MARKDOWN_COMPONENTS}>
          {text}
        </ReactMarkdown>
      </AnswerViewport>
    </div>
  );
}

function PendingAnswer({ text, streaming = true }: { text: string; streaming?: boolean }) {
  const reducedMotion = useReducedMotion();

  return (
    <m.div
      data-testid="pending-note-stream-answer"
      initial={reducedMotion ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={reducedMotion ? reducedMotionFade : playful}
    >
      <Answer text={text} streaming={streaming} />
      <StreamingCaret />
    </m.div>
  );
}

/**
 * Rewrite the agent's [[42]] block markers into clickable links.
 *
 * Done as a text transform before markdown rather than as a rehype plugin: the
 * markers are the model's own convention, not markdown, and keeping the
 * rewrite here means the markdown pipeline stays shared with the reader.
 *
 * ⚠ Matches a whole bracket blob, not a single number. Models group references
 * as "[[16], [42]]" often enough that a strict single-number pattern leaves
 * raw brackets sitting in the rendered answer.
 */
function withCitationLinks(text: string): string {
  return text
    .replace(/\[\[([0-9,;\s[\]]+?)\]\]/g, (whole, inner: string) => {
      const seqs = inner.match(/\d+/g);
      if (!seqs) return whole;
      return seqs.map((seq) => `[¶${seq}](#blk-${seq})`).join(' ');
    })
    // ⚠ Sweep up markers that carry no block number: models given the WEB
    // tool improvise "[[WEB]]" for a claim that came from outside the paper.
    // There is nothing to link to, and left alone it renders as literal
    // brackets mid-sentence. The trail below already names every page opened,
    // so dropping the marker loses no information.
    .replace(/\s*\[\[[^\]\d]*?\]\]/g, '');
}

function CitationChips({
  cited,
  onJump,
}: {
  cited: number[];
  onJump: (seq: number) => void;
}) {
  const { pageFor } = usePageMap();
  if (!cited.length) return null;
  return (
    <div className="note-cites">
      {citeChips(cited, pageFor).map((chip) => (
        <button
          key={chip.seq}
          type="button"
          onClick={() => onJump(chip.seq)}
          className="note-cite"
          title={chip.title}
        >
          {chip.label}
        </button>
      ))}
    </div>
  );
}

function Quote({ kind, quote }: { kind: string; quote: string | null }) {
  if (kind === 'document') {
    return <div className="note-quote note-quote-figure">On the whole paper</div>;
  }
  if (kind === 'figure') {
    return <div className="note-quote note-quote-figure">On this figure</div>;
  }
  if (kind === 'equation') {
    return <div className="note-quote note-quote-figure">On this equation</div>;
  }
  if (kind === 'table') {
    // Never the quote: a table's quote is its whole transcription.
    return <div className="note-quote note-quote-figure">On this table</div>;
  }
  if (!quote) {
    return <div className="note-quote note-quote-figure">On this passage</div>;
  }
  return <div className="note-quote">“{quote}”</div>;
}

/**
 * Destructive actions get one step of friction.
 *
 * Delete sits next to "Follow up" in a strip of quiet buttons, and a note can
 * represent a minute of model time and a question you may not remember how you
 * phrased. Arming the button rather than opening a dialog keeps the cost of a
 * deliberate delete at two clicks and the cost of a misclick at zero.
 */
function DeleteButton({ onConfirm }: { onConfirm: (button: HTMLElement) => void }) {
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    if (!armed) return;
    const t = setTimeout(() => setArmed(false), 3000);
    return () => clearTimeout(t);
  }, [armed]);
  return (
    <button
      type="button"
      className={armed ? 'is-armed' : ''}
      onClick={(e) => (armed ? onConfirm(e.currentTarget) : setArmed(true))}
    >
      {armed ? 'Really?' : 'Delete'}
    </button>
  );
}

export function PendingNoteCard({
  note,
  onRetry,
  onDismiss,
  onJump,
}: {
  note: PendingNote;
  onRetry: () => void;
  onDismiss: () => void;
  onJump?: (seq: number) => void;
}) {
  return (
    <article className="note-card is-pending">
      <CardEyebrow
        tone="pending"
        seq={note.anchorSequenceId}
        onJump={onJump}
        right={<ModelTag name={note.model} />}
      />
      <Quote kind={note.anchorKind} quote={note.quote} />
      <div className="note-question" dir={textDirection(note.question) ?? 'auto'}>{note.question}</div>
      {note.error ? (
        <>
          <div className="note-error">{note.error}</div>
          <div className="note-actions">
            <button type="button" onClick={onRetry}>Retry</button>
            <button type="button" onClick={onDismiss}>Dismiss</button>
          </div>
        </>
      ) : (
        <>
          {/* Keep the reasoning rows with the streaming answer and let the live
              status shift to writing after its first token. */}
          <Reasoning steps={note.steps} live writing={Boolean(note.answer)} onJump={onJump} />
          {note.notice && (
            <div className="model-fallback-notice" role="status">{note.notice}</div>
          )}
          {note.answer ? (
            // Still streaming: withhold a half-written LaTeX span so the reader
            // doesn't watch raw markup type itself out and then snap into a symbol.
            <>
              <PendingAnswer
                text={withCitationLinks(maskIncompleteMath(note.answer))}
                streaming={!note.verifying}
              />
              <EvidencePanel report={null} verifying={note.verifying} />
            </>
          ) : null}
        </>
      )}
    </article>
  );
}

export function NoteCardView({
  group,
  active,
  onFocus,
  onJump,
  onDelete,
  onFollowUp,
  onFlip,
  drag = null,
  inDeck = false,
  study = null,
}: {
  group: NoteGroup;
  active: boolean;
  onFocus: () => void;
  onJump: (seq: number) => void;
  onDelete: (noteId: string) => void;
  onFollowUp: (parentNoteId: string, question: string) => void;
  /** Move this card to the other margin; null when only one margin fits. */
  onFlip: (() => void) | null;
  /** Drag-to-stack wiring; null inside a deck, where the deck is the handle. */
  drag?: CardDrag | null;
  /** Rendered face-up inside a deck: the deck owns the frame and the eyebrow. */
  inDeck?: boolean;
  study?: StudyState | null;
}) {
  const [followUp, setFollowUp] = useState('');
  const [composing, setComposing] = useState(false);
  const followUpRef = useRef<HTMLTextAreaElement>(null);
  useAutoGrowTextarea(followUpRef, followUp, 240);
  const last = group.replies.length ? group.replies[group.replies.length - 1] : group.root;
  const { dragging, isDropTarget, zoneProps, gripProps } = useCardDrag(drag);
  const rootModel = group.root.model || group.root.requested_model;

  // Focus without scrolling, see the note in AskComposer: an autoFocus here
  // yanks the article away from the passage the note is about.
  useEffect(() => {
    if (composing) followUpRef.current?.focus({ preventScroll: true });
  }, [composing]);

  const send = () => {
    const q = followUp.trim();
    if (!q) return;
    onFollowUp(last.id, q);
    setFollowUp('');
    setComposing(false);
  };

  // Study front: the prompt only. Everything the answer would give away stays
  // behind the reveal.
  if (study && !study.revealed) {
    return (
      <div className="note-body is-study-front">
        <Quote kind={group.root.anchor_kind} quote={group.root.anchor_quote} />
        <div className="note-question" dir={textDirection(group.root.question) ?? 'auto'}>{group.root.question}</div>
        <button type="button" className="card-reveal" onClick={study.onReveal}>
          Reveal answer
        </button>
      </div>
    );
  }

  const body = (
    <>
      <Quote kind={group.root.anchor_kind} quote={group.root.anchor_quote} />
      <div className="note-question" dir={textDirection(group.root.question) ?? 'auto'}>{group.root.question}</div>

      <Collapsible max={inDeck ? 400 : 300}>
        <Answer text={withCitationLinks(group.root.answer)} />
        <CitationChips cited={group.root.cited_sequence_ids} onJump={onJump} />

        {group.replies.map((reply) => (
          <div key={reply.id} className="note-reply">
            <div className="note-question" dir={textDirection(reply.question) ?? 'auto'}>{reply.question}</div>
            {/* Follow-ups inherit the root's model, so the tag is only worth
                the space when something actually answered differently. */}
            {(reply.model || reply.requested_model) !== rootModel && (
              <ModelTag name={reply.model || reply.requested_model} />
            )}
            <Answer text={withCitationLinks(reply.answer)} />
            <CitationChips cited={reply.cited_sequence_ids} onJump={onJump} />
            <Reasoning steps={reply.agent_steps} onJump={onJump} />
            <EvidencePanel report={reply.grounding} onJump={(_doc, seq) => onJump(seq)} />
          </div>
        ))}
      </Collapsible>

      {/* ⚠ Outside the Collapsible, deliberately. A long answer is clipped at
          300px with a "show more"; a trail placed inside gets clipped with it,
          so the one control that says how the answer was grounded is reachable
          only by first expanding the thing you were trying to check. It is
          collapsed by default anyway, so it costs one line here. */}
      <Reasoning steps={group.root.agent_steps} onJump={onJump} />
      {/* Same placement, same reason: the claim-by-claim check is the other
          half of "how this was answered", and must stay reachable on a
          clipped card. Notes are single-paper, so the document id is dropped. */}
      <EvidencePanel report={group.root.grounding} onJump={(_doc, seq) => onJump(seq)} />

      <div className="note-footer">
        {composing ? (
          <div className="note-followup">
            <textarea
              dir="auto"
              ref={followUpRef}
              rows={2}
              value={followUp}
              placeholder="Follow up…"
              onChange={(e) => setFollowUp(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  send();
                }
                if (e.key === 'Escape') {
                  e.preventDefault();
                  setComposing(false);
                }
              }}
            />
            <div className="note-actions">
              <button type="button" onClick={send} disabled={!followUp.trim()}>Ask</button>
              <button type="button" onClick={() => setComposing(false)}>Cancel</button>
              <span className="note-hint">
                stays on {group.root.requested_model || group.root.model || 'this model'}
              </span>
            </div>
          </div>
        ) : (
          <div className="note-actions note-actions-quiet">
            <button type="button" onClick={() => setComposing(true)}>Follow up</button>
            <DeleteButton
              onConfirm={(button) => {
                const restore = focusAfterRemoval(button, '.note-card, .note-body');
                onDelete(group.root.id);
                restore();
              }}
            />
            {onFlip && (
              <button
                type="button"
                className="note-flip"
                onClick={onFlip}
                title={`Move to the ${group.root.margin_side === 'right' ? 'left' : 'right'} margin`}
              >
                {group.root.margin_side === 'right' ? '←' : '→'}
              </button>
            )}
          </div>
        )}
      </div>
    </>
  );

  if (inDeck) return <div className="note-body">{body}</div>;

  return (
    <article
      className={[
        'note-card is-ai',
        active ? 'is-active' : '',
        dragging ? 'is-dragging' : '',
        isDropTarget ? 'is-drop-target' : '',
      ].filter(Boolean).join(' ')}
      onMouseEnter={onFocus}
      {...zoneProps}
    >
      <CardEyebrow
        tone="ai"
        seq={group.root.anchor_sequence_id}
        onJump={onJump}
        grip={<CardGrip {...gripProps} />}
        right={
          <>
            {group.replies.length > 0 && (
              <span className="note-thread-count" title={`${group.replies.length} follow-ups`}>
                +{group.replies.length}
              </span>
            )}
            <ModelTag name={rootModel} />
          </>
        }
      />
      {body}
    </article>
  );
}
