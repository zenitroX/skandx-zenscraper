import { useEffect, useState } from 'react';
import { api, type LoginProfile, type Proxy } from '../api';
import { formatDate } from '../components';
import { go } from '../App';

const STATUS = {
  never: { label: 'Not logged in', cls: 'pending' },
  ok: { label: 'Logged in', cls: 'done' },
  expired: { label: 'Expired', cls: 'failed' },
} as const;

export default function Logins() {
  const [profiles, setProfiles] = useState<LoginProfile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [cookieFor, setCookieFor] = useState<LoginProfile | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);
  const [proxies, setProxies] = useState<Proxy[]>([]);

  const load = () => api.listProfiles().then(setProfiles, (e) => setError(e.message));
  useEffect(() => {
    load();
    api.listProxies().then(setProxies, () => {});
  }, []);

  const remove = async (p: LoginProfile) => {
    if (confirmDelete !== p.id) return setConfirmDelete(p.id);
    setConfirmDelete(null);
    try {
      await api.deleteProfile(p.id);
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Logins</h1>
          <p className="muted">
            Save a logged-in session for sites that need an account, then attach it to templates.
          </p>
        </div>
        <button className="btn primary" onClick={() => setCreating(true)}>
          New login
        </button>
      </div>

      <div className="notice warn">
        Some sites (e.g. LinkedIn, Instagram, Facebook) forbid automated access in their terms and may restrict
        accounts that use it. Only use accounts and sites you are allowed to scrape.
      </div>
      {error && <div className="notice error">{error}</div>}
      {creating && <NewLogin proxies={proxies} onCancel={() => setCreating(false)} />}
      {cookieFor && (
        <CookieImport
          profile={cookieFor}
          onDone={() => {
            setCookieFor(null);
            load();
          }}
        />
      )}

      {profiles === null ? (
        <p className="muted">Loading…</p>
      ) : profiles.length === 0 ? (
        !creating && (
          <div className="empty">
            <h2>No saved logins</h2>
            <p>Log in to a site once in our browser; your templates can then scrape pages that need that account.</p>
          </div>
        )
      ) : (
        <div className="table-wrap">
          <table className="list">
            <thead>
              <tr>
                <th>Name</th>
                <th>Login page</th>
                <th>Status</th>
                <th>Proxy</th>
                <th>Cookies</th>
                <th>Last used</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {profiles.map((p) => (
                <tr key={p.id}>
                  <td className="strong">{p.name}</td>
                  <td className="url-cell" title={p.start_url}>
                    {p.start_url}
                  </td>
                  <td>
                    <span className={`badge ${STATUS[p.status].cls}`}>{STATUS[p.status].label}</span>
                  </td>
                  <td className="muted">{proxies.find((x) => x.id === p.proxy_id)?.name ?? 'None'}</td>
                  <td>{p.cookie_count}</td>
                  <td className="muted">{formatDate(p.last_used_at)}</td>
                  <td className="actions">
                    <button className="btn primary small" onClick={() => go(`/logins/${p.id}/browser`)}>
                      {p.status === 'never' ? 'Log in' : 'Log in again'}
                    </button>
                    <button className="btn small" onClick={() => setCookieFor(p)}>
                      Import cookies
                    </button>
                    <button className="btn small danger" onClick={() => remove(p)} onBlur={() => setConfirmDelete(null)}>
                      {confirmDelete === p.id ? 'Confirm delete' : 'Delete'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function NewLogin({ proxies, onCancel }: { proxies: Proxy[]; onCancel: () => void }) {
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [proxyId, setProxyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const start = url.includes('://') ? url : `https://${url}`;
      const p = await api.createProfile({
        name: name.trim() || new URL(start).hostname,
        start_url: start,
        proxy_id: proxyId,
      });
      go(`/logins/${p.id}/browser`);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <form className="card form-card" onSubmit={submit}>
      <h3>New login</h3>
      {error && <div className="notice error">{error}</div>}
      <label className="label">
        Login page address
        <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/login" autoFocus />
      </label>
      <label className="label">
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. My LinkedIn account" />
      </label>
      <label className="label">
        Proxy
        <select value={proxyId ?? ''} onChange={(e) => setProxyId(e.target.value ? Number(e.target.value) : null)}>
          <option value="">No proxy (this server's IP)</option>
          {proxies.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
        <span className="hint">
          Templates using this login go through the same proxy. Sites distrust logins that jump between IP addresses.
        </span>
      </label>
      <div className="row end">
        <button type="button" className="btn" onClick={onCancel}>
          Cancel
        </button>
        <button className="btn primary" disabled={!url.trim()}>
          Open browser and log in
        </button>
      </div>
    </form>
  );
}

function CookieImport({ profile, onDone }: { profile: LoginProfile; onDone: () => void }) {
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    let cookies: unknown;
    try {
      cookies = JSON.parse(text);
    } catch {
      return setError('That is not valid JSON. Paste the exported cookie list exactly as copied.');
    }
    if (!Array.isArray(cookies)) return setError('Expected a JSON list of cookies: [ {...}, {...} ]');
    try {
      await api.importCookies(profile.id, cookies);
      onDone();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <form className="card form-card" onSubmit={submit}>
      <h3>Import cookies into “{profile.name}”</h3>
      <ol className="small muted steps">
        <li>In your own browser, log in to the site.</li>
        <li>
          Install a cookie export extension (for example <strong>Cookie-Editor</strong>), open it on that site and choose{' '}
          <strong>Export → JSON</strong>.
        </li>
        <li>Paste the result below.</li>
      </ol>
      {error && <div className="notice error">{error}</div>}
      <textarea
        className="mono"
        rows={8}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder='[{"name": "session", "value": "…", "domain": ".example.com", …}]'
      />
      <div className="row end">
        <button type="button" className="btn" onClick={onDone}>
          Cancel
        </button>
        <button className="btn primary" disabled={!text.trim()}>
          Import
        </button>
      </div>
    </form>
  );
}
