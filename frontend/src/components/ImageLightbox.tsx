import { useCallback, useEffect, useRef, useState } from 'react';
import { AnimatePresence, m, useReducedMotion } from 'motion/react';
import { restoreFocus, useFocusTrap } from '../motion/useFocusTrap';
import { Pressable, calm, playful, reducedMotionFade } from '../motion';

/**
 * Click any content image to open it full-screen over a blurred page.
 *
 * Deliberately a single delegated listener on `document` rather than an
 * `onClick` threaded through every image render site. Figures, equation
 * fallback images, VLM-rendered book figures and anything inside a markdown
 * body are rendered by five different components, and several of them build
 * their <img> from raw markdown — there is no one place to hook. A delegated
 * listener catches all of them, including images that don't exist yet.
 *
 * Because it is opt-OUT, the exclusion list below is the whole contract:
 * anything not excluded is treated as content worth enlarging.
 */

/** Images that are chrome or a control, not content to be examined. */
const EXCLUDED = [
  // The lightbox's own image. Without this the overlay cannot be closed by
  // clicking it: the backdrop's onClick clears the state and this listener
  // immediately sets it again from the very click that closed it, so the
  // overlay just sits there. Caught in a browser, not by types.
  '.lightbox-backdrop',
  '.paper-cover',      // library card thumbnail — clicking it opens the paper
  '.composer-thumb',   // the little "asking about this" chip in a composer
  'a[href]',           // an image standing in for a link
  'button',
  '[role="button"]',
  '[data-no-lightbox]',
].join(', ');

/**
 * Below this, an image is an icon or an avatar rather than something with
 * numbers to read. Measured against the natural size, not the rendered one:
 * a large figure scaled down into a narrow column is exactly the case this
 * feature exists for.
 */
const MIN_NATURAL_WIDTH = 80;

/** Content worth enlarging: not excluded, loaded, and not an icon. */
function isEligible(img: HTMLImageElement): boolean {
  if (img.closest(EXCLUDED)) return false;
  // A broken image has naturalWidth 0 and nothing worth showing.
  return !!img.naturalWidth && img.naturalWidth >= MIN_NATURAL_WIDTH;
}

export function ImageLightbox() {
  const [image, setImage] = useState<{ src: string; alt: string } | null>(null);
  const reducedMotion = useReducedMotion();
  const close = useCallback(() => setImage(null), []);
  const backdropRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const openerRef = useRef<HTMLImageElement | null>(null);
  // The backdrop is gone by onExitComplete, so remember it while it is open.
  const closingBackdrop = useRef<HTMLDivElement | null>(null);
  const handleKeyDown = useFocusTrap({
    active: !!image,
    containerRef: backdropRef,
    initialFocusRef: closeRef,
    onEscape: close,
  });

  useEffect(() => {
    if (image) closingBackdrop.current = backdropRef.current;
  }, [image]);

  useEffect(() => {
    const open = (img: HTMLImageElement) => {
      openerRef.current = img;
      setImage({ src: img.currentSrc || img.src, alt: img.alt || '' });
    };

    const onClick = (e: MouseEvent) => {
      // Leave modified clicks alone — those are "open in new tab" and friends.
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
        return;
      }
      const target = e.target as HTMLElement | null;
      if (!target || target.tagName !== 'IMG') return;

      const img = target as HTMLImageElement;
      if (!isEligible(img)) return;

      e.preventDefault();
      open(img);
    };

    // Eligible images are Tab stops so keyboard users can open them.
    const markTabStop = (img: HTMLImageElement) => {
      if (isEligible(img)) img.tabIndex = 0;
    };
    const onImgLoad = (e: Event) => {
      if (e.target instanceof HTMLImageElement) markTabStop(e.target);
    };
    Array.from(document.images).forEach((img) => {
      if (img.complete) markTabStop(img);
    });

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || (e.key !== 'Enter' && e.key !== ' ')) return;
      const target = e.target as HTMLElement | null;
      if (!target || target.tagName !== 'IMG') return;
      const img = target as HTMLImageElement;
      if (!isEligible(img)) return;
      e.preventDefault();
      open(img);
    };

    document.addEventListener('click', onClick);
    document.addEventListener('load', onImgLoad, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('click', onClick);
      document.removeEventListener('load', onImgLoad, true);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, []);

  // The page behind must not scroll while it's open.
  useEffect(() => {
    if (!image) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = previousOverflow;
    };
  }, [image]);

  return (
    // React restores focus to the exiting close button during the commit, so
    // hand focus back to the image once the exit has finished (as Sheet does).
    <AnimatePresence onExitComplete={() => restoreFocus(openerRef.current, closingBackdrop.current)}>
      {image && (
    <m.div
      key={image.src}
      ref={backdropRef}
      className="lightbox-backdrop"
      onClick={close}
      onKeyDown={handleKeyDown}
      role="dialog"
      aria-modal="true"
      aria-label={image.alt || 'Enlarged image'}
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0, pointerEvents: 'none' }}
      transition={reducedMotion ? reducedMotionFade : calm}
    >
      {/* No stopPropagation: clicking the image closes it again, so the whole
          thing behaves as the toggle it looks like. */}
      <m.div
        className="lightbox-paper"
        initial={reducedMotion ? { opacity: 0 } : { opacity: 0, scale: 0.92 }}
        animate={reducedMotion ? { opacity: 1 } : { opacity: 1, scale: 1 }}
        transition={reducedMotion ? reducedMotionFade : playful}
      >
        <img className="lightbox-image" src={image.src} alt={image.alt} />
      </m.div>
      <Pressable ref={closeRef} type="button" className="lightbox-close" onClick={close} aria-label="Close image">
        &times;
      </Pressable>
    </m.div>
      )}
    </AnimatePresence>
  );
}
