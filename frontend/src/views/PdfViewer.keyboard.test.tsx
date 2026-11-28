import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PaperMeta } from '../api';
import { __resetRegistry } from '../keyboard/registry';
import { PdfViewer } from './PdfViewer';

vi.mock('../components/UserMenu', () => ({ UserMenuInline: () => null }));
vi.mock('pdfjs-dist/build/pdf.worker.min.mjs?url', () => ({ default: 'worker.js' }));
vi.mock('react-pdf/dist/Page/AnnotationLayer.css', () => ({}));
vi.mock('react-pdf/dist/Page/TextLayer.css', () => ({}));
vi.mock('react-pdf', async () => {
  const React = await import('react');
  return {
    pdfjs: { GlobalWorkerOptions: {} },
    Document: ({ children, onLoadSuccess }: { children: React.ReactNode; onLoadSuccess: (d: { numPages: number }) => void }) => {
      React.useEffect(() => onLoadSuccess({ numPages: 3 }), [onLoadSuccess]);
      return <div>{children}</div>;
    },
    Page: ({ pageNumber }: { pageNumber: number }) => <div data-testid="page">{pageNumber}</div>,
  };
});

afterEach(() => __resetRegistry());

const paper = { id: 'p1', original_filename: 'a.pdf', title: 'Doc' } as unknown as PaperMeta;

function setup() {
  render(<PdfViewer paper={paper} onBack={() => {}} onReadStructured={() => {}} />);
}

describe('PdfViewer page keys', () => {
  it('PageDown/PageUp change page when focus is in the viewer', () => {
    setup();
    const region = document.querySelector('[tabindex="0"]') as HTMLElement;
    expect(screen.getByTestId('page')).toHaveTextContent('1');
    fireEvent.keyDown(region, { key: 'PageDown' });
    expect(screen.getByTestId('page')).toHaveTextContent('2');
    fireEvent.keyDown(region, { key: 'PageDown' });
    fireEvent.keyDown(region, { key: 'PageDown' });
    expect(screen.getByTestId('page')).toHaveTextContent('3');
    fireEvent.keyDown(region, { key: 'PageUp' });
    expect(screen.getByTestId('page')).toHaveTextContent('2');
  });

  it('Ctrl/Alt/Meta + PageDown/PageUp (browser tab switching) are not swallowed', () => {
    setup();
    const region = document.querySelector('[tabindex="0"]') as HTMLElement;
    for (const mod of ['ctrlKey', 'altKey', 'metaKey']) {
      const down = fireEvent.keyDown(region, { key: 'PageDown', [mod]: true });
      expect(down).toBe(true); // not default-prevented
    }
    expect(screen.getByTestId('page')).toHaveTextContent('1');
  });

  it('PageDown in the page-number input does not change page', () => {
    setup();
    fireEvent.keyDown(screen.getByDisplayValue('1'), { key: 'PageDown' });
    expect(screen.getByTestId('page')).toHaveTextContent('1');
  });
});
