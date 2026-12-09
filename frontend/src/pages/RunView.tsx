import { useEffect, useState } from 'react';
import { api, type RunDetail } from '../api';
import { ResultsTable, StatusBadge, Warnings, duration, formatDate } from '../components';
import SiteInfoCard from '../SiteInfoCard';
import { go } from '../App';

const POLL_MS = 1500;

export default function RunView({ runId, readOnly = false }: { runId: number; readOnly?: boolean }) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let timer: number | undefined;
    let cancelled = false;
    const load = async () => {
      try {
        const r = await api.getRun(runId);
        if (cancelled) return;
        setRun(r);
        if (r.status === 'pending' || r.status === 'running') timer = window.setTimeout(load, POLL_MS);
      } catch (e) {
        if (!cancelled) setError((e as Error).message);
      }
    };
    load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [runId]);

  if (error && !run) return <div className="page"><div className="notice error">{error}</div></div>;
  if (!run) return <div className="page"><p className="muted">Loading…</p></div>;

  const columns = run.spec.detail?.strategy === 'bank_notice'
    ? [...new Set((run.rows ?? []).flatMap(Object.keys))]
    : [...run.spec.fields, ...(run.spec.detail?.fields ?? [])].map((f) => f.name);
  const busy = run.status === 'pending' || run.status === 'running';

  async function nextBatch() {
    if (!run) return;
    setStarting(true);
    setError(null);
    try {
      const next = await api.startRun(run.template_id);
      go('/runs/' + next.id);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setStarting(false);
    }
  }

  async function download(format: 'csv' | 'json') {
    setError(null);
    try {
      const file = await api.exportRun(runId, format);
      const url = URL.createObjectURL(file);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'run-' + runId + '.' + format;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setError((err as Error).message);
    }
  }


  return (
    <div className="page">
      <div className="page-head">
        <div>
          <a href={`#/templates/${run.template_id}/runs`} className="muted small">
            ← All runs
          </a>
          <h1>
            Run #{run.id} <StatusBadge status={run.status} />
          </h1>
          <p className="muted small">
            {run.spec.url} · started {formatDate(run.created_at)} · {duration(run)}
            {run.attempts && run.attempts > 1 ? ` · ${run.attempts} attempts` : ''}
          </p>
        </div>
        {run.status === 'done' && (
          <div className="row">
            <button className="btn" onClick={() => download('csv')}>Download CSV</button>
            <button className="btn" onClick={() => download('json')}>Download JSON</button>
          </div>
        )}
      </div>
      {error && <div className="notice error" role="alert">{error}</div>}
      {busy && (
        <div className="notice info">
          {run.progress ?? 'Scraping…'} <span className="muted">(updates automatically)</span>
        </div>
      )}
      {run.error && (
        <div className="notice error">
          {run.error}
          {run.error.includes('login has expired') && run.spec.login_profile_id && (
            <>
              {' '}
              <a href={`#/logins/${run.spec.login_profile_id}/browser`}>Log in again</a>
            </>
          )}
        </div>
      )}
      {run.site?.notice_batch && (
        <section className="notice" aria-label="Notice batch progress">
          <p><strong>{run.site.notice_batch.total} matching notices on source</strong></p>
          <p>{run.site.notice_batch.checked} processed by scraper | {run.site.notice_batch.remaining} remaining
            {run.site.notice_batch.failed > 0 && <> | {run.site.notice_batch.failed} could not be read in this batch</>}
          </p>
          {!readOnly && run.site.notice_batch.remaining > 0 && (
            <button className="btn primary" disabled={busy || starting} onClick={nextBatch}>
              {starting ? 'Starting...' : 'Get next batch'}
            </button>
          )}
        </section>
      )}
      <Warnings warnings={run.warnings} />
      {run.site && (
        <div className="run-site">
          <SiteInfoCard site={run.site} defaultOpen={run.status === 'failed'} />
        </div>
      )}
      {run.rows && (
        <>
          <h2>{run.rows.length} rows</h2>
          <ResultsTable columns={columns} rows={run.rows} />
        </>
      )}
    </div>
  );
}
