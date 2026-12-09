import { useEffect, useState } from 'react';
import { api, type Proxy, type ProxyCheck, type ProxyInput } from '../api';

export default function Proxies() {
  const [proxies, setProxies] = useState<Proxy[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<Proxy | 'new' | null>(null);
  const [checking, setChecking] = useState<number | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);

  const load = () => api.listProxies().then(setProxies, (e) => setError(e.message));
  useEffect(() => {
    load();
  }, []);

  const check = async (p: Proxy) => {
    setChecking(p.id);
    setError(null);
    try {
      await api.checkProxy(p.id);
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setChecking(null);
    }
  };

  const remove = async (p: Proxy) => {
    if (confirmDelete !== p.id) return setConfirmDelete(p.id);
    setConfirmDelete(null);
    try {
      await api.deleteProxy(p.id);
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Proxies</h1>
          <p className="muted">
            Route scraping through other IP addresses. Residential proxies get blocked far less than server
            (data-center) addresses.
          </p>
        </div>
        <button className="btn primary" onClick={() => setEditing('new')}>
          Add proxy
        </button>
      </div>
      {error && <div className="notice error">{error}</div>}
      {editing && (
        <ProxyForm
          proxy={editing === 'new' ? null : editing}
          onDone={(saved) => {
            setEditing(null);
            load().then(() => saved && check(saved));
          }}
        />
      )}

      {proxies === null ? (
        <p className="muted">Loading…</p>
      ) : proxies.length === 0 ? (
        !editing && (
          <div className="empty">
            <h2>No proxies yet</h2>
            <p>
              Without a proxy, sites see this server's own IP address. Add the address your proxy provider gives you
              (for a rotating proxy, its gateway address).
            </p>
          </div>
        )
      ) : (
        <div className="table-wrap">
          <table className="list">
            <thead>
              <tr>
                <th>Name</th>
                <th>Address</th>
                <th>Last check</th>
                <th>Time zone</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {proxies.map((p) => (
                <tr key={p.id}>
                  <td className="strong">{p.name}</td>
                  <td className="mono">
                    {p.server}
                    {p.username && <span className="muted"> · {p.username}</span>}
                  </td>
                  <td>
                    <CheckResult check={p.last_check} />
                  </td>
                  <td className="muted">{p.timezone ?? 'Server default'}</td>
                  <td className="actions">
                    <button className="btn primary small" onClick={() => check(p)} disabled={checking !== null}>
                      {checking === p.id ? 'Testing…' : 'Test'}
                    </button>
                    <button className="btn small" onClick={() => setEditing(p)}>
                      Edit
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

function CheckResult({ check }: { check: ProxyCheck | null }) {
  if (!check) return <span className="muted">Not tested</span>;
  if (!check.ok) {
    return (
      <span>
        <span className="badge failed">Not working</span>
        <div className="small error-text">{check.error}</div>
      </span>
    );
  }
  const where = [check.city, check.country].filter(Boolean).join(', ');
  return (
    <span>
      <span className="badge done">Working</span> {check.ip}
      {where && <span className="muted"> · {where}</span>}
      {check.org && <div className="muted small">{check.org}</div>}
      {check.datacenter && (
        <div className="small warn-text">Looks like a data-center IP; protected sites may still block it.</div>
      )}
    </span>
  );
}

function ProxyForm({ proxy, onDone }: { proxy: Proxy | null; onDone: (saved: Proxy | null) => void }) {
  const [name, setName] = useState(proxy?.name ?? '');
  const [server, setServer] = useState(proxy?.server ?? '');
  const [username, setUsername] = useState(proxy?.username ?? '');
  const [password, setPassword] = useState('');
  const [timezone, setTimezone] = useState(proxy?.timezone ?? '');
  const [locale, setLocale] = useState(proxy?.locale ?? '');
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const body: ProxyInput = {
      name: name.trim() || server.trim(),
      server: server.trim(),
      username: username.trim() || null,
      timezone: timezone.trim() || null,
      locale: locale.trim() || null,
    };
    // Leaving the password empty when editing keeps the saved one
    if (password || !proxy) body.password = password || null;
    try {
      onDone(proxy ? await api.updateProxy(proxy.id, body) : await api.createProxy(body));
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <form className="card form-card" onSubmit={submit}>
      <h3>{proxy ? `Edit “${proxy.name}”` : 'Add proxy'}</h3>
      {error && <div className="notice error">{error}</div>}
      <label className="label">
        Proxy address
        <input
          value={server}
          onChange={(e) => setServer(e.target.value)}
          placeholder="http://gate.provider.com:7000  or  socks5://host:1080"
          autoFocus
        />
      </label>
      <div className="row">
        <label className="label grow">
          Username
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
        </label>
        <label className="label grow">
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder={proxy?.has_password ? 'Saved (leave empty to keep)' : ''}
            autoComplete="new-password"
          />
        </label>
      </div>
      <label className="label">
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. US residential" />
      </label>
      <div className="row">
        <label className="label grow">
          Time zone
          <input value={timezone} onChange={(e) => setTimezone(e.target.value)} placeholder="Filled in by Test" />
        </label>
        <label className="label grow">
          Language
          <input value={locale} onChange={(e) => setLocale(e.target.value)} placeholder="en-US" />
        </label>
      </div>
      <p className="muted small">
        The browser's clock and language are set to match the proxy's country, as a real visitor from there would
        have. Testing the proxy fills in the time zone automatically.
      </p>
      <div className="row end">
        <button type="button" className="btn" onClick={() => onDone(null)}>
          Cancel
        </button>
        <button className="btn primary" disabled={!server.trim()}>
          {proxy ? 'Save' : 'Add and test'}
        </button>
      </div>
    </form>
  );
}
