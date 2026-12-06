import { useEffect, useState } from 'react';
import { api, type Run, type Template } from '../api';
import { StatusBadge, duration, formatDate } from '../components';
import { go } from '../App';

export default function RunList({ templateId, readOnly = false }: { templateId?: number; readOnly?: boolean }) {
  const [template, setTemplate] = useState<Template | null>(null);
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const report = (e: Error) => { if (active) setError(e.message); };
    if (templateId !== undefined) {
      api.getTemplate(templateId).then((value) => { if (active) setTemplate(value); }, report);
    }
    const runsRequest = templateId === undefined ? api.listRecentRuns() : api.listRuns(templateId);
    runsRequest.then((value) => { if (active) setRuns(value); }, report);
    return () => { active = false; };
  }, [templateId]);

  const runNow = async () => {
    if (templateId === undefined) return;
    try {
      const r = await api.startRun(templateId);
      go(`/runs/${r.id}`);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <a href="#/" className="muted small">
            ← Templates
          </a>
          <h1>{template?.name ?? 'Recent runs'}</h1>
        </div>
        {templateId !== undefined && !readOnly && <div className="row">
          <a href={`#/templates/${templateId}`} className="btn">
            Edit template
          </a>
          <button className="btn primary" onClick={runNow}>
            Run now
          </button>
        </div>}
      </div>
      {error && <div className="notice error">{error}</div>}
      {runs === null ? (
        <p className="muted">Loading…</p>
      ) : runs.length === 0 ? (
        <p className="muted">No runs yet.</p>
      ) : (
        <div className="table-wrap">
          <table className="list">
            <thead>
              <tr>
                <th>Run</th>
                {templateId === undefined && <th>Template</th>}
                <th>Status</th>
                <th>Rows</th>
                <th>Warnings</th>
                <th>Started</th>
                <th>Duration</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} className="clickable" onClick={() => go(`/runs/${r.id}`)}>
                  <td>
                    <a href={`#/runs/${r.id}`}>#{r.id}</a>
                  </td>
                  {templateId === undefined && <td>#{r.template_id}</td>}
                  <td>
                    <StatusBadge status={r.status} />
                  </td>
                  <td>{r.row_count ?? '—'}</td>
                  <td>{r.warnings.length || '—'}</td>
                  <td className="muted">{formatDate(r.created_at)}</td>
                  <td className="muted">{duration(r)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
