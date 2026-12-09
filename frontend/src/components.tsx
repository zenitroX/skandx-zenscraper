import type { Row, Run } from './api';

const MAX_DISPLAY_ROWS = 500;

export function ResultsTable({ columns, rows }: { columns: string[]; rows: Row[] }) {
  if (rows.length === 0) return <p className="muted">No rows.</p>;
  const shown = rows.slice(0, MAX_DISPLAY_ROWS);
  return (
    <div className="table-wrap">
      <table className="results">
        <thead>
          <tr>
            <th className="num">#</th>
            {columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((row, i) => (
            <tr key={i}>
              <td className="num muted">{i + 1}</td>
              {columns.map((c) => (
                <td key={c}>
                  <Cell value={row[c]} />
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > shown.length && (
        <p className="muted small">
          Showing the first {shown.length} of {rows.length} rows. Export to see everything.
        </p>
      )}
    </div>
  );
}

function Cell({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === '') return <span className="muted">—</span>;
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="muted">[ ]</span>;
    return (
      <ul className="cell-list">
        {value.map((v, i) => (
          <li key={i}>
            <Cell value={v} />
          </li>
        ))}
      </ul>
    );
  }
  const text = String(value);
  if (/^https?:\/\//.test(text)) {
    return (
      <a href={text} target="_blank" rel="noreferrer" className="cell-link" title={text}>
        {text}
      </a>
    );
  }
  return <span className="cell-text">{text}</span>;
}

export function StatusBadge({ status }: { status: Run['status'] }) {
  return <span className={`badge ${status}`}>{status}</span>;
}

export function Warnings({ warnings }: { warnings: string[] }) {
  if (warnings.length === 0) return null;
  return (
    <div className="notice warn">
      {warnings.map((w) => (
        <div key={w}>{w}</div>
      ))}
    </div>
  );
}

export function formatDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : '—';
}

export function duration(run: Run): string {
  if (!run.finished_at) return '—';
  const ms = new Date(run.finished_at).getTime() - new Date(run.created_at).getTime();
  return `${(ms / 1000).toFixed(1)}s`;
}
