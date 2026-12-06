import { useEffect, useMemo, useState } from 'react';
import type { FieldSpec } from '../api';

/** What the picker inside the preview reports when an element is clicked. */
export interface PickMessage {
  tag: string;
  text: string;
  attrs: Record<string, string>;
  unique: string;
  similar: { selector: string; count: number };
  list: { selector: string; count: number; relative: string } | null;
  inList: { relative: string; found: number; total: number } | null;
}

/** A field being drafted, plus the list selector it implies (for highlighting). */
export interface Candidate extends FieldSpec {
  listSelector: string | null;
}

type Scope = 'item' | 'list' | 'single' | 'all';

interface Props {
  pick: PickMessage;
  listSelector: string | null;
  /** Offer "make a list of similar items" (not on detail pages, which describe one item) */
  allowList?: boolean;
  takenNames: string[];
  onCandidate: (c: Candidate | null) => void;
  onAdd: (field: FieldSpec, newListSelector: string | null) => void;
  onParent: () => void;
  onCancel: () => void;
}

export default function PickDialog({
  pick,
  listSelector,
  allowList = true,
  takenNames,
  onCandidate,
  onAdd,
  onParent,
  onCancel,
}: Props) {
  const scopes = useMemo(() => {
    const out: { key: Scope; label: string; hint: string }[] = [];
    if (pick.inList) {
      out.push({
        key: 'item',
        label: 'In each list item',
        hint: `Found in ${pick.inList.found} of ${pick.inList.total} items`,
      });
    }
    if (allowList && !listSelector && pick.list) {
      out.push({
        key: 'list',
        label: 'Make a list of similar items',
        hint: `${pick.list.count} items found. Each one becomes a row`,
      });
    }
    out.push({
      key: 'single',
      label: listSelector ? 'Once for the whole page' : 'Only this element',
      hint: listSelector ? 'Same value repeated on every row' : 'One value',
    });
    if (pick.similar.count > 1) {
      out.push({ key: 'all', label: 'All matches as a list of values', hint: `${pick.similar.count} values in one cell` });
    }
    return out;
  }, [pick, listSelector, allowList]);

  const attrOptions = useMemo(() => ['text', 'html', ...Object.keys(pick.attrs)], [pick]);

  const [scope, setScope] = useState<Scope>(scopes[0].key);
  const [attr, setAttr] = useState(() => defaultAttr(pick));
  const [name, setName] = useState(() => suggestName(pick, defaultAttr(pick), takenNames));

  // Reset the form whenever a new element is clicked
  useEffect(() => {
    setScope(scopes[0].key);
    setAttr(defaultAttr(pick));
    setName(suggestName(pick, defaultAttr(pick), takenNames));
  }, [pick]);

  const draft = useMemo((): Candidate => {
    const base = { name: name.trim(), attr, multiple: false, transform: 'none' as const };
    switch (scope) {
      case 'item':
        return { ...base, selector: pick.inList!.relative, scope: 'item', listSelector };
      case 'list':
        return { ...base, selector: pick.list!.relative, scope: 'item', listSelector: pick.list!.selector };
      case 'all':
        return { ...base, selector: pick.similar.selector, scope: 'page', multiple: true, listSelector };
      default:
        return { ...base, selector: pick.unique, scope: 'page', listSelector };
    }
  }, [scope, attr, name, pick, listSelector]);

  useEffect(() => {
    onCandidate(draft);
  }, [draft, onCandidate]);
  useEffect(() => () => onCandidate(null), [onCandidate]);

  const nameError = !draft.name ? 'Enter a name' : takenNames.includes(draft.name) ? 'Name already used' : null;
  const sample = attr === 'text' ? pick.text : attr === 'html' ? '(HTML content)' : pick.attrs[attr];

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (nameError) return;
    const { listSelector: newList, ...field } = draft;
    onAdd(field, scope === 'list' ? newList : null);
  };

  return (
    <form className="card pick" onSubmit={submit}>
      <div className="card-head">
        <h3>
          Add field <code>&lt;{pick.tag}&gt;</code>
        </h3>
        <div className="row">
          <button type="button" className="btn small" onClick={onParent} title="Select the element that contains this one">
            Select parent
          </button>
          <button type="button" className="icon-btn" onClick={onCancel} aria-label="Cancel">
            ×
          </button>
        </div>
      </div>

      <label className="label">
        Field name
        <input value={name} onChange={(e) => setName(e.target.value)} autoFocus />
      </label>
      {nameError && draft.name && <div className="field-error">{nameError}</div>}

      <label className="label">
        Extract
        <select value={attr} onChange={(e) => setAttr(e.target.value)}>
          {attrOptions.map((a) => (
            <option key={a} value={a}>
              {a === 'text' ? 'Text' : a === 'html' ? 'HTML' : `Attribute: ${a}`}
            </option>
          ))}
        </select>
      </label>
      <div className="sample" title={sample}>
        {sample || <span className="muted">(empty)</span>}
      </div>

      <div className="label">Which elements</div>
      <div className="scopes">
        {scopes.map((s) => (
          <label key={s.key} className={`scope ${scope === s.key ? 'on' : ''}`}>
            <input type="radio" name="scope" checked={scope === s.key} onChange={() => setScope(s.key)} />
            <span>
              <strong>{s.label}</strong>
              <small>{s.hint}</small>
            </span>
          </label>
        ))}
      </div>

      <div className="selector-preview">
        {scope === 'list' && (
          <div>
            List: <code>{pick.list!.selector}</code>
          </div>
        )}
        Selector: <code>{draft.selector}</code>
      </div>

      <div className="row end">
        <button type="button" className="btn" onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className="btn primary" disabled={!!nameError}>
          Add field
        </button>
      </div>
    </form>
  );
}

function defaultAttr(pick: PickMessage): string {
  if (pick.tag === 'img' && pick.attrs.src) return 'src';
  if (pick.text) return 'text';
  if (pick.attrs.href) return 'href';
  if (pick.attrs.src) return 'src';
  return 'text';
}

function suggestName(pick: PickMessage, attr: string, taken: string[]): string {
  let base = attr === 'href' ? 'link' : attr === 'src' ? 'image' : '';
  if (!base) {
    // Use the last class in the selector, e.g. "span.product-price" -> "product_price"
    const cls = pick.unique.split(/\s*>\s*/).pop()!.match(/\.([A-Za-z][\w-]*)/);
    base = cls ? cls[1].replace(/-/g, '_').toLowerCase() : pick.tag === 'a' ? 'link' : 'field';
  }
  let name = base;
  for (let i = 2; taken.includes(name); i++) name = `${base}_${i}`;
  return name;
}
