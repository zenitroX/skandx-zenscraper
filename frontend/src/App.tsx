import { useEffect, useState } from 'react';
import TemplateList from './pages/TemplateList';
import Editor from './pages/Editor';
import RunList from './pages/RunList';
import RunView from './pages/RunView';
import Logins from './pages/Logins';
import LiveBrowser from './pages/LiveBrowser';
import Proxies from './pages/Proxies';
import Admin from './pages/Admin';
import { api, User } from './api';

// Hash routes: #/  #/templates/new  #/templates/3  #/templates/3/runs  #/runs/7  #/logins  #/logins/2/browser #/admin
function useHashRoute(): string[] {
  const read = () => window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  const [parts, setParts] = useState(read);
  useEffect(() => {
    const onChange = () => setParts(read());
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);
  return parts;
}

export function go(path: string) {
  window.location.hash = path;
}

export default function App() {
  const [section, id, sub] = useHashRoute();
  const [currentUser, setCurrentUser] = useState<User | null>(null);
  const [loadingAuth, setLoadingAuth] = useState(true);
  const [loginUser, setLoginUser] = useState('');
  const [loginPass, setLoginPass] = useState('');
  const [loginError, setLoginError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    // Check if user has an active session token
    const token = localStorage.getItem('zs_api_key');
    if (token) {
      api.getMe()
        .then((u) => {
          setCurrentUser(u);
          setLoadingAuth(false);
        })
        .catch(() => {
          localStorage.removeItem('zs_api_key');
          setCurrentUser(null);
          setLoadingAuth(false);
        });
    } else {
      setLoadingAuth(false);
    }
  }, []);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginError(null);
    setSubmitting(true);
    try {
      const res = await api.login(loginUser, loginPass);
      localStorage.setItem('zs_api_key', res.token);
      setCurrentUser(res.user);
      setLoginUser('');
      setLoginPass('');
    } catch (err: any) {
      setLoginError(err.message || 'Incorrect username or password');
    } finally {
      setSubmitting(false);
    }
  };

  const handleLogout = () => {
    localStorage.removeItem('zs_api_key');
    setCurrentUser(null);
    window.location.hash = '#/';
  };

  // 1. Initial authentication loading state
  if (loadingAuth) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100vh', background: 'var(--bg)' }}>
        <div style={{ textAlign: 'center' }}>
          <div className="brand" style={{ fontSize: '28px', color: 'var(--text)', marginBottom: '8px' }}>
            Zen<span style={{ color: 'var(--amber)' }}>scrape</span>
          </div>
          <p style={{ color: 'var(--muted)', fontSize: '14px' }}>Verifying authentication...</p>
        </div>
      </div>
    );
  }

  // 2. Full-Screen Login Protection: Nobody sees the tool without logging in
  if (!currentUser) {
    return (
      <div
        style={{
          minHeight: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'linear-gradient(135deg, #0d2d49 0%, #165a8c 60%, #1a6699 100%)',
          padding: '20px',
        }}
      >
        <div
          className="card"
          style={{
            maxWidth: '420px',
            width: '100%',
            padding: '36px 32px',
            borderRadius: '12px',
            background: 'var(--surface)',
            boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.3), 0 10px 10px -5px rgba(0, 0, 0, 0.2)',
          }}
        >
          <div style={{ textAlign: 'center', marginBottom: '28px' }}>
            <div style={{ fontFamily: 'var(--serif)', fontSize: '34px', fontWeight: 600, letterSpacing: '-0.01em', color: 'var(--navy)' }}>
              Zen<span style={{ color: 'var(--amber)' }}>scrape</span>
            </div>
            <p style={{ color: 'var(--muted)', fontSize: '13px', margin: '6px 0 0' }}>
              Sign in to access your web scraping control panel
            </p>
          </div>

          {loginError && (
            <div
              style={{
                background: 'var(--danger-soft)',
                border: '1px solid #fecaca',
                color: 'var(--danger)',
                padding: '10px 14px',
                borderRadius: '6px',
                fontSize: '13px',
                marginBottom: '16px',
              }}
            >
              ⚠️ {loginError}
            </div>
          )}

          <form onSubmit={handleLogin} style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            <div>
              <label style={{ display: 'block', fontSize: '13px', fontWeight: 600, marginBottom: '6px' }}>
                Username
              </label>
              <input
                type="text"
                required
                autoFocus
                value={loginUser}
                onChange={(e) => setLoginUser(e.target.value)}
                placeholder="superadmin or username"
                style={{ padding: '10px 12px', fontSize: '14px' }}
              />
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '13px', fontWeight: 600, marginBottom: '6px' }}>
                Password
              </label>
              <input
                type="password"
                required
                value={loginPass}
                onChange={(e) => setLoginPass(e.target.value)}
                placeholder="••••••••••••"
                style={{ padding: '10px 12px', fontSize: '14px' }}
              />
            </div>

            <button
              type="submit"
              className="btn primary"
              disabled={submitting}
              style={{
                marginTop: '8px',
                padding: '10px',
                fontSize: '14px',
                fontWeight: 600,
                display: 'flex',
                justifyContent: 'center',
                alignItems: 'center',
                gap: '8px',
              }}
            >
              {submitting ? 'Authenticating...' : 'Sign In to Control Panel'}
            </button>
          </form>

          <div style={{ borderTop: '1px solid var(--border)', marginTop: '24px', paddingTop: '16px', textAlign: 'center' }}>
            <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
              🔒 Protected Environment. Unauthorized access is prohibited.
            </span>
          </div>
        </div>
      </div>
    );
  }

  // 3. Authenticated: Render the full application
  const canAccessAdmin = currentUser.role === 'superadmin' || currentUser.role === 'admin';

  let page;
  if (section === 'templates' && id === 'new' && canAccessAdmin) page = <Editor key="new" />;
  else if (section === 'templates' && id && sub === 'runs') page = <RunList templateId={Number(id)} readOnly={!canAccessAdmin} />;
  else if (section === 'templates' && id && canAccessAdmin) page = <Editor key={id} templateId={Number(id)} />;
  else if (section === 'runs' && id) page = <RunView key={id} runId={Number(id)} readOnly={!canAccessAdmin} />;
  else if (section === 'runs') page = <RunList key="all-runs" />;
  else if (section === 'logins' && id && sub === 'browser' && canAccessAdmin) page = <LiveBrowser key={id} profileId={Number(id)} />;
  else if (section === 'logins' && canAccessAdmin) page = <Logins />;
  else if (section === 'proxies' && canAccessAdmin) page = <Proxies />;
  else if (section === 'admin' && canAccessAdmin) page = <Admin />;
  else if (section === 'bank-notices') page = <TemplateList key="notices" notices readOnly={!canAccessAdmin} />;
  else page = <TemplateList key="websites" readOnly={!canAccessAdmin} />;

  return (
    <div className="app">
      <header className="topbar">
        <a href="#/" className="brand">
          Zen<span>scrape</span> 3.0
        </a>
        <nav>
          <a href="#/">Website Templates</a>
          <a href="#/bank-notices">Bank Notice Crawler</a>
          <a href="#/runs">Runs</a>
          {canAccessAdmin && <><a href="#/logins">Logins</a>
          <a href="#/proxies">Proxies</a></>}
          {canAccessAdmin && (
            <a href="#/admin" style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
              🛡️ Admin
            </a>
          )}
          {canAccessAdmin && <a href="#/templates/new" className="btn primary small">
            New template
          </a>}

          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '10px',
              marginLeft: '12px',
              borderLeft: '1px solid rgba(255, 255, 255, 0.22)',
              paddingLeft: '12px',
            }}
          >
            <span style={{ fontSize: '12px', background: 'var(--amber)', color: '#1a263b', padding: '2px 9px', borderRadius: '999px', fontWeight: 700 }}>
              {currentUser.role.toUpperCase()}
            </span>
            <span style={{ fontSize: '13px', color: '#ffffff', fontWeight: 500 }}>
              {currentUser.username}
            </span>
            <button
              className="btn small"
              style={{
                background: 'transparent',
                border: '1px solid rgba(255, 255, 255, 0.28)',
                color: '#ffffff',
                padding: '3px 8px',
                cursor: 'pointer',
              }}
              onClick={handleLogout}
              title="Sign out of your account"
            >
              Sign out
            </button>
          </div>
        </nav>
      </header>

      <main className="content">{page}</main>
    </div>
  );
}
