/**
 * Screens whose code is fetched only when it is needed.
 *
 * The reading and desk screens carry the Markdown and KaTeX renderer, the
 * largest part of the app's own JavaScript. A visitor who only sees the
 * landing or sign-in page should not download it.
 */
import { Component, Suspense, lazy, useState } from 'react';
import type { ComponentType, ReactNode } from 'react';

/**
 * Like React.lazy, with a `preload()` that fetches ahead of time. A screen that
 * mounts after its code has arrived renders in the same pass, so moving to it
 * shows no loading frame.
 */
export function preloadable<P extends object>(load: () => Promise<ComponentType<P>>) {
  let loaded: ComponentType<P> | null = null;
  let pending: Promise<{ default: ComponentType<P> }> | null = null;
  const preload = () => {
    pending ??= load().then(
      (component) => {
        loaded = component;
        return { default: component };
      },
      (error: unknown) => {
        pending = null;
        throw error;
      },
    );
    return pending;
  };
  const Deferred = lazy(preload) as unknown as ComponentType<P>;

  function Screen(props: P) {
    // Chosen once per mount: switching component type later would remount the
    // screen and lose what the reader was doing.
    const [Chosen] = useState(() => loaded ?? Deferred);
    return <Chosen {...props} />;
  }

  return Object.assign(Screen, { preload });
}

/** A screen's code can be missing: the network dropped, or a deploy replaced it. */
class LoadBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="h-screen flex flex-col items-center justify-center gap-3 text-[13px]" role="alert" style={{ color: 'var(--muted)' }}>
        This screen could not be loaded.
        <button type="button" className="underline" onClick={() => window.location.reload()}>
          Reload
        </button>
      </div>
    );
  }
}

export function LazyScreen({ children }: { children: ReactNode }) {
  return (
    <LoadBoundary>
      <Suspense
        fallback={
          <div className="h-screen flex items-center justify-center text-[13px]" role="status" style={{ color: 'var(--muted)' }}>
            Loading…
          </div>
        }
      >
        {children}
      </Suspense>
    </LoadBoundary>
  );
}
