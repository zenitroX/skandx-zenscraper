import type { FieldSpec } from '../api';

const TRANSFORMS: { value: FieldSpec['transform']; label: string }[] = [
  { value: 'none', label: 'As is' },
  { value: 'number', label: 'Number' },
  { value: 'integer', label: 'Whole number' },
  { value: 'india_datetime', label: 'Indian date and time (ISO)' },
  { value: 'regex', label: 'Pattern…' },
];

interface Props {
  title: string;
  fields: FieldSpec[];
  /** Show the "whole page" option (only meaningful in list mode) */
  listMode: boolean;
  onChange: (fields: FieldSpec[]) => void;
}

/** Editable list of a template's fields. */
export default function FieldList({ title, fields, listMode, onChange }: Props) {
  const update = (i: number, patch: Partial<FieldSpec>) =>
    onChange(fields.map((f, j) => (j === i ? { ...f, ...patch } : f)));

  return (
    <div className="card">
      <div className="card-head">
        <h3>
          {title} ({fields.length})
        </h3>
      </div>
      {fields.length === 0 && <p className="muted small">No fields yet. Click data in the page to add one.</p>}
      {fields.map((f, i) => (
        <div key={i} className="field-row">
          <div className="row">
            <input
              className="field-name"
              value={f.name}
              onChange={(e) => update(i, { name: e.target.value })}
              aria-label="Field name"
            />
            <select value={f.attr} onChange={(e) => update(i, { attr: e.target.value })} aria-label="Extract">
              {[...new Set(['text', 'html', 'href', 'src', 'alt', 'title', f.attr])].map((a) => (
                <option key={a} value={a}>
                  {a}
                </option>
              ))}
            </select>
            <button
              className="icon-btn"
              onClick={() => onChange(fields.filter((_, j) => j !== i))}
              aria-label={`Remove ${f.name}`}
            >
              ×
            </button>
          </div>
          <input
            className="mono"
            value={f.selector}
            onChange={(e) => update(i, { selector: e.target.value })}
            aria-label="CSS selector"
          />
          <div className="row small wrap">
            <label className="check">
              Clean
              <select
                className="inline-select"
                value={f.transform}
                onChange={(e) => update(i, { transform: e.target.value as FieldSpec['transform'] })}
              >
                {TRANSFORMS.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="check">
              <input type="checkbox" checked={f.multiple} onChange={(e) => update(i, { multiple: e.target.checked })} />
              All matches
            </label>
            {listMode && (
              <label className="check">
                <input
                  type="checkbox"
                  checked={f.scope === 'page'}
                  onChange={(e) => update(i, { scope: e.target.checked ? 'page' : 'item' })}
                />
                Whole page
              </label>
            )}
          </div>
          {f.transform === 'regex' && (
            <input
              className="mono"
              value={f.pattern ?? ''}
              onChange={(e) => update(i, { pattern: e.target.value })}
              placeholder="e.g. SKU: (\S+)  (the part in brackets is kept)"
              aria-label="Pattern"
            />
          )}
        </div>
      ))}
    </div>
  );
}
