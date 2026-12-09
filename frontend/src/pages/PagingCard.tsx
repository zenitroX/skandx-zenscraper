import type { Pagination } from '../api';

const TYPES: { value: Pagination['type']; label: string; hint: string }[] = [
  { value: 'none', label: 'First page only', hint: '' },
  { value: 'next_button', label: '"Next" button or link', hint: 'Follows the Next button until it disappears.' },
  {
    value: 'url_pattern',
    label: 'Page number in the address',
    hint: 'Page 1 is the address above; pages 2, 3… use this pattern.',
  },
  { value: 'infinite_scroll', label: 'Infinite scroll', hint: 'Scrolls down until no more items load.' },
  { value: 'load_more', label: '"Load more" button', hint: 'Clicks the button until it disappears.' },
];

interface Props {
  pagination: Pagination;
  picking: boolean;
  onChange: (p: Pagination) => void;
  /** Start picking the Next / Load more button in the preview */
  onPick: () => void;
}

/** How a template reaches the results beyond the first page. */
export default function PagingCard({ pagination, picking, onChange, onPick }: Props) {
  const type = TYPES.find((t) => t.value === pagination.type)!;
  const set = (patch: Partial<Pagination>) => onChange({ ...pagination, ...patch });
  const needsButton = pagination.type === 'next_button' || pagination.type === 'load_more';

  return (
    <div className="card">
      <div className="card-head">
        <h3>More pages</h3>
      </div>
      <select value={pagination.type} onChange={(e) => set({ type: e.target.value as Pagination['type'] })}>
        {TYPES.map((t) => (
          <option key={t.value} value={t.value}>
            {t.label}
          </option>
        ))}
      </select>
      {type.hint && <p className="muted small">{type.hint}</p>}

      {needsButton && (
        <>
          <div className="row">
            <input
              className="mono"
              value={pagination.next_selector ?? ''}
              onChange={(e) => set({ next_selector: e.target.value })}
              placeholder="Button selector"
              aria-label="Button selector"
            />
            <button className={`btn small ${picking ? 'primary' : ''}`} onClick={onPick}>
              {picking ? 'Click it…' : 'Pick'}
            </button>
          </div>
          {picking && (
            <div className="notice info">
              Click the {pagination.type === 'load_more' ? '“Load more”' : '“Next”'} button in the page.
            </div>
          )}
        </>
      )}

      {pagination.type === 'url_pattern' && (
        <input
          className="mono"
          value={pagination.url_pattern ?? ''}
          onChange={(e) => set({ url_pattern: e.target.value })}
          placeholder="https://site.com/products?page={page}"
          aria-label="Page address pattern"
        />
      )}

      {pagination.type !== 'none' && (
        <label className="check">
          {pagination.type === 'infinite_scroll' ? 'Scroll at most' : pagination.type === 'load_more' ? 'Click at most' : 'At most'}
          <input
            type="number"
            className="num-input"
            min={1}
            max={500}
            value={pagination.max_pages}
            onChange={(e) => set({ max_pages: Math.max(1, Math.min(500, Number(e.target.value) || 1)) })}
          />
          {pagination.type === 'infinite_scroll' ? 'times' : pagination.type === 'load_more' ? 'times' : 'pages'}
        </label>
      )}
    </div>
  );
}

/** "https://x.com/list?page=2" -> "https://x.com/list?page={page}" (or null if no page number found) */
export function guessUrlPattern(href: string | undefined): string | null {
  if (!href) return null;
  const m = href.match(/([?&/](?:page|p|pg|pagina|seite)[=/-]?)(\d+)/i);
  return m ? href.replace(m[0], `${m[1]}{page}`) : null;
}
