import { useEffect, useState } from 'react';
import { AdminMetrics, User, api } from '../api';

export default function Admin() {
  const [metrics, setMetrics] = useState<AdminMetrics | null>(null);
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [activeTab, setActiveTab] = useState<'overview' | 'users'>('overview');

  // New user form state
  const [newUsername, setNewUsername] = useState('');
  const [newEmail, setNewEmail] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [newRole, setNewRole] = useState<'admin' | 'viewer'>('admin');
  const [userError, setUserError] = useState<string | null>(null);
  const [userSuccess, setUserSuccess] = useState<string | null>(null);

  const [currentUser, setCurrentUser] = useState<User | null>(null);

  const loadData = async () => {
    try {
      const [m, u, me] = await Promise.all([api.getAdminMetrics(), api.listUsers(), api.getMe()]);
      setMetrics(m);
      setUsers(u);
      setCurrentUser(me);
      setError(null);
    } catch (e: any) {
      setError(e.message || 'Failed to load Admin metrics');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
    if (!autoRefresh) return;
    const interval = setInterval(loadData, 5000);
    return () => clearInterval(interval);
  }, [autoRefresh]);

  const handleCancelRun = async (runId: number) => {
    if (!confirm(`Are you sure you want to cancel Run #${runId}?`)) return;
    try {
      await api.cancelRun(runId);
      await loadData();
    } catch (e: any) {
      alert(e.message || 'Failed to cancel run');
    }
  };

  const handleCleanSnapshots = async () => {
    try {
      const res = await api.cleanupSnapshots();
      alert(`Cleanup complete: removed ${res.removed_count} expired page snapshots.`);
      await loadData();
    } catch (e: any) {
      alert(e.message || 'Failed to clean snapshots');
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setUserError(null);
    setUserSuccess(null);
    try {
      await api.createUser({
        username: newUsername,
        email: newEmail,
        password: newPassword,
        role: newRole,
      });
      setUserSuccess(`User "${newUsername}" created successfully!`);
      setNewUsername('');
      setNewEmail('');
      setNewPassword('');
      const u = await api.listUsers();
      setUsers(u);
    } catch (err: any) {
      setUserError(err.message || 'Failed to create user');
    }
  };

  const handleDeleteUser = async (id: number, username: string) => {
    if (!confirm(`Delete user account "${username}"?`)) return;
    try {
      await api.deleteUser(id);
      const u = await api.listUsers();
      setUsers(u);
    } catch (err: any) {
      alert(err.message || 'Failed to delete user');
    }
  };

  if (loading && !metrics) {
    return (
      <div className="page">
        <p style={{ color: 'var(--muted)', textAlign: 'center', padding: '40px' }}>Loading SuperAdmin Control Center...</p>
      </div>
    );
  }

  if (error && !metrics) {
    return (
      <div className="page">
        <div className="card" style={{ borderLeft: '4px solid var(--danger)', padding: '20px' }}>
          <h2>Access Denied or Connection Error</h2>
          <p>{error}</p>
          <p style={{ fontSize: '13px', color: 'var(--muted)' }}>
            Please make sure you are logged in with the <strong>SuperAdmin</strong> account.
          </p>
          <button className="btn primary" onClick={() => (window.location.hash = '#/')}>
            Return to Dashboard
          </button>
        </div>
      </div>
    );
  }

  const { system, browser, scraper, proxy, active_runs } = metrics!;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>
            🛡️ SuperAdmin Control & Performance Center
          </h1>
          <p style={{ color: 'var(--muted)', margin: '4px 0 0' }}>
            Real-time server telemetry, Playwright browser engine capacity, and scraper fleet control.
          </p>
        </div>
        <div className="row">
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '13px', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
            />
            Live Auto-Refresh (5s)
          </label>
          <button className="btn small" onClick={loadData}>
            ↻ Refresh
          </button>
          <button className="btn small" onClick={handleCleanSnapshots}>
            🧹 Clean Snapshots
          </button>
        </div>
      </div>

      {/* Navigation tabs */}
      <div style={{ display: 'flex', gap: '10px', borderBottom: '1px solid var(--border)', marginBottom: '20px' }}>
        <button
          onClick={() => setActiveTab('overview')}
          style={{
            background: 'none',
            border: 'none',
            borderBottom: activeTab === 'overview' ? '2px solid var(--accent)' : '2px solid transparent',
            color: activeTab === 'overview' ? 'var(--accent)' : 'var(--muted)',
            fontWeight: activeTab === 'overview' ? 600 : 400,
            padding: '8px 16px',
            cursor: 'pointer',
            fontSize: '14px',
          }}
        >
          Performance Telemetry
        </button>
        <button
          onClick={() => setActiveTab('users')}
          style={{
            background: 'none',
            border: 'none',
            borderBottom: activeTab === 'users' ? '2px solid var(--accent)' : '2px solid transparent',
            color: activeTab === 'users' ? 'var(--accent)' : 'var(--muted)',
            fontWeight: activeTab === 'users' ? 600 : 400,
            padding: '8px 16px',
            cursor: 'pointer',
            fontSize: '14px',
          }}
        >
          Staff & User Management ({users.length})
        </button>
      </div>

      {activeTab === 'overview' && (
        <>
          {/* Key Metric Highlight Row */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '16px', marginBottom: '24px' }}>
            <div className="card" style={{ padding: '16px', borderTop: '4px solid #2563eb' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted)', textTransform: 'uppercase', fontWeight: 600 }}>Scrape Success Rate</div>
              <div style={{ fontSize: '28px', fontWeight: 700, margin: '6px 0', color: scraper.success_rate_percent >= 90 ? 'var(--ok)' : 'var(--danger)' }}>
                {scraper.success_rate_percent}%
              </div>
              <div style={{ fontSize: '13px', color: 'var(--muted)' }}>
                {scraper.runs_done} successful / {scraper.runs_failed} failed
              </div>
            </div>

            <div className="card" style={{ padding: '16px', borderTop: '4px solid #10b981' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted)', textTransform: 'uppercase', fontWeight: 600 }}>Total Rows Extracted</div>
              <div style={{ fontSize: '28px', fontWeight: 700, margin: '6px 0', color: 'var(--text)' }}>
                {scraper.total_rows_extracted.toLocaleString()}
              </div>
              <div style={{ fontSize: '13px', color: 'var(--muted)' }}>
                Across {scraper.total_runs} total job executions
              </div>
            </div>

            <div className="card" style={{ padding: '16px', borderTop: '4px solid #8b5cf6' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted)', textTransform: 'uppercase', fontWeight: 600 }}>Browser Workers</div>
              <div style={{ fontSize: '28px', fontWeight: 700, margin: '6px 0', color: 'var(--text)' }}>
                {browser.batch_slots_in_use + browser.interactive_slots_in_use} / {browser.batch_slots_total + browser.interactive_slots_total}
              </div>
              <div style={{ fontSize: '13px', color: 'var(--muted)' }}>
                Engine: {browser.channel || 'Chromium'} ({browser.version || 'Latest'})
              </div>
            </div>

            <div className="card" style={{ padding: '16px', borderTop: '4px solid #f59e0b' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted)', textTransform: 'uppercase', fontWeight: 600 }}>RAM & Swap Usage</div>
              <div style={{ fontSize: '28px', fontWeight: 700, margin: '6px 0', color: system.memory_percent > 85 ? 'var(--danger)' : 'var(--text)' }}>
                {system.memory_percent}%
              </div>
              <div style={{ fontSize: '13px', color: 'var(--muted)' }}>
                {system.memory_used_mb} MB used / {system.memory_total_mb} MB total ({system.swap_used_mb} MB swap)
              </div>
            </div>
          </div>

          {/* System Telemetry & Browser Engine */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))', gap: '20px', marginBottom: '24px' }}>
            {/* System Health */}
            <div className="card" style={{ padding: '20px' }}>
              <h2 style={{ margin: '0 0 16px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                🖥️ Server Hardware Telemetry
              </h2>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px', marginBottom: '4px' }}>
                    <span>CPU Load Averages:</span>
                    <span className="mono">{system.cpu_load_1m} (1m), {system.cpu_load_5m} (5m), {system.cpu_load_15m} (15m)</span>
                  </div>
                </div>

                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px', marginBottom: '4px' }}>
                    <span>System Memory (RAM):</span>
                    <span className="mono">{system.memory_used_mb} MB / {system.memory_total_mb} MB ({system.memory_percent}%)</span>
                  </div>
                  <div style={{ background: '#e5e7eb', height: '8px', borderRadius: '4px', overflow: 'hidden' }}>
                    <div
                      style={{
                        background: system.memory_percent > 85 ? 'var(--danger)' : 'var(--ok)',
                        width: `${Math.min(100, system.memory_percent)}%`,
                        height: '100%',
                      }}
                    />
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '2px' }}>
                    Free RAM: {system.memory_free_mb} MB | Swap configured: {system.swap_total_mb} MB (used: {system.swap_used_mb} MB)
                  </div>
                </div>

                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px', marginBottom: '4px' }}>
                    <span>Disk SSD Storage:</span>
                    <span className="mono">{system.disk_used_gb} GB / {system.disk_total_gb} GB ({system.disk_percent}%)</span>
                  </div>
                  <div style={{ background: '#e5e7eb', height: '8px', borderRadius: '4px', overflow: 'hidden' }}>
                    <div
                      style={{
                        background: system.disk_percent > 85 ? 'var(--danger)' : '#3b82f6',
                        width: `${Math.min(100, system.disk_percent)}%`,
                        height: '100%',
                      }}
                    />
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '2px' }}>
                    Available SSD space: {system.disk_free_gb} GB
                  </div>
                </div>

                <div style={{ fontSize: '12px', color: 'var(--muted)', paddingTop: '8px', borderTop: '1px solid var(--border)' }}>
                  Server Uptime: {Math.floor(system.uptime_seconds / 3600)} hours, {Math.floor((system.uptime_seconds % 3600) / 60)} minutes
                </div>
              </div>
            </div>

            {/* Playwright Headless Browser Telemetry */}
            <div className="card" style={{ padding: '20px' }}>
              <h2 style={{ margin: '0 0 16px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                🌐 Browser Engine & Worker Slots
              </h2>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px' }}>
                  <span>Browser Channel:</span>
                  <span className="mono" style={{ fontWeight: 600, color: 'var(--ok)' }}>
                    {browser.channel === 'chrome' ? 'Google Chrome (Stealth)' : browser.channel || 'Chromium'}
                  </span>
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px' }}>
                  <span>Interactive Slots (Live Preview / Logins):</span>
                  <span className="mono">{browser.interactive_slots_in_use} / {browser.interactive_slots_total} in use</span>
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px' }}>
                  <span>Batch Scraper Slots (Background Jobs):</span>
                  <span className="mono">{browser.batch_slots_in_use} / {browser.batch_slots_total} in use</span>
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px' }}>
                  <span>Active Live Login Sessions:</span>
                  <span className="mono">{browser.active_live_sessions}</span>
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px' }}>
                  <span>Proxy Pool Health:</span>
                  <span>
                    <strong style={{ color: 'var(--ok)' }}>{proxy.healthy_proxies} healthy</strong>
                    {proxy.failing_proxies > 0 && <span style={{ color: 'var(--danger)', marginLeft: '6px' }}>({proxy.failing_proxies} failing)</span>}
                    <span style={{ color: 'var(--muted)', marginLeft: '6px' }}>/ {proxy.total_proxies} total</span>
                  </span>
                </div>

                <div style={{ fontSize: '12px', color: 'var(--muted)', paddingTop: '8px', borderTop: '1px solid var(--border)' }}>
                  Bot Fingerprint Masking: <span style={{ color: 'var(--ok)', fontWeight: 600 }}>Active (stealth.js + Chromium flags)</span>
                </div>
              </div>
            </div>
          </div>

          {/* Active Running Scrapes Live Table */}
          <div className="card" style={{ padding: '20px', marginBottom: '24px' }}>
            <h2 style={{ margin: '0 0 16px', display: 'flex', alignItems: 'center', gap: '8px' }}>
              ⚡ Active Live Scrape Monitor ({active_runs.length})
            </h2>
            {active_runs.length === 0 ? (
              <p style={{ color: 'var(--muted)', margin: 0, padding: '16px 0', textAlign: 'center' }}>
                No scraper jobs currently running. The system is idle and ready for new tasks.
              </p>
            ) : (
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px' }}>
                <thead>
                  <tr style={{ borderBottom: '2px solid var(--border)', textAlign: 'left' }}>
                    <th style={{ padding: '8px' }}>Run ID</th>
                    <th style={{ padding: '8px' }}>Template</th>
                    <th style={{ padding: '8px' }}>Live Progress</th>
                    <th style={{ padding: '8px' }}>Attempt</th>
                    <th style={{ padding: '8px' }}>Started At</th>
                    <th style={{ padding: '8px', textAlign: 'right' }}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {active_runs.map((r) => (
                    <tr key={r.id} style={{ borderBottom: '1px solid var(--border)' }}>
                      <td style={{ padding: '8px' }} className="mono">
                        <a href={`#/runs/${r.id}`}>#{r.id}</a>
                      </td>
                      <td style={{ padding: '8px', fontWeight: 600 }}>{r.template_name}</td>
                      <td style={{ padding: '8px' }}>
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', color: 'var(--accent)' }}>
                          <span className="spinner" style={{ width: '10px', height: '10px' }} />
                          {r.progress}
                        </span>
                      </td>
                      <td style={{ padding: '8px' }}>{r.attempts}</td>
                      <td style={{ padding: '8px', color: 'var(--muted)' }}>
                        {r.created_at ? new Date(r.created_at).toLocaleTimeString() : '—'}
                      </td>
                      <td style={{ padding: '8px', textAlign: 'right' }}>
                        <button
                          className="btn danger small"
                          onClick={() => handleCancelRun(r.id)}
                          title="Terminate this job immediately"
                        >
                          Cancel Run
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </>
      )}

      {activeTab === 'users' && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 340px', gap: '24px' }}>
          {/* User List */}
          <div className="card" style={{ padding: '20px' }}>
            <h2 style={{ margin: '0 0 16px' }}>Staff Accounts & Access</h2>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px' }}>
              <thead>
                <tr style={{ borderBottom: '2px solid var(--border)', textAlign: 'left' }}>
                  <th style={{ padding: '8px' }}>Username</th>
                  <th style={{ padding: '8px' }}>Email</th>
                  <th style={{ padding: '8px' }}>Role</th>
                  <th style={{ padding: '8px' }}>Last Login</th>
                  <th style={{ padding: '8px', textAlign: 'right' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.id} style={{ borderBottom: '1px solid var(--border)' }}>
                    <td style={{ padding: '8px', fontWeight: 600 }}>{u.username}</td>
                    <td style={{ padding: '8px', color: 'var(--muted)' }}>{u.email}</td>
                    <td style={{ padding: '8px' }}>
                      <span
                        style={{
                          display: 'inline-block',
                          padding: '2px 8px',
                          borderRadius: '12px',
                          fontSize: '11px',
                          fontWeight: 600,
                          background: u.role === 'superadmin' ? '#dbeafe' : '#f3f4f6',
                          color: u.role === 'superadmin' ? '#1d4ed8' : '#374151',
                        }}
                      >
                        {u.role.toUpperCase()}
                      </span>
                    </td>
                    <td style={{ padding: '8px', color: 'var(--muted)' }}>
                      {u.last_login_at ? new Date(u.last_login_at).toLocaleString() : 'Never'}
                    </td>
                    <td style={{ padding: '8px', textAlign: 'right' }}>
                      <button
                        className="btn small danger"
                        onClick={() => handleDeleteUser(u.id, u.username)}
                        disabled={u.role === 'superadmin' && users.filter((x) => x.role === 'superadmin').length <= 1}
                        title="Remove user account"
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Add User Form */}
          <div className="card" style={{ padding: '20px' }}>
            <h2 style={{ margin: '0 0 16px' }}>Add Staff / Operator Account</h2>
            {userError && (
              <div style={{ color: 'var(--danger)', fontSize: '13px', marginBottom: '12px' }}>{userError}</div>
            )}
            {userSuccess && (
              <div style={{ color: 'var(--ok)', fontSize: '13px', marginBottom: '12px' }}>{userSuccess}</div>
            )}
            <form onSubmit={handleCreateUser} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={{ display: 'block', fontSize: '12px', marginBottom: '4px', color: 'var(--muted)' }}>
                  Username
                </label>
                <input
                  type="text"
                  required
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  placeholder="e.g. operator1"
                />
              </div>

              <div>
                <label style={{ display: 'block', fontSize: '12px', marginBottom: '4px', color: 'var(--muted)' }}>
                  Email
                </label>
                <input
                  type="email"
                  required
                  value={newEmail}
                  onChange={(e) => setNewEmail(e.target.value)}
                  placeholder="operator@example.com"
                />
              </div>

              <div>
                <label style={{ display: 'block', fontSize: '12px', marginBottom: '4px', color: 'var(--muted)' }}>
                  Initial Password
                </label>
                <input
                  type="password"
                  required
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="At least 6 characters"
                />
              </div>

              <div>
                <label style={{ display: 'block', fontSize: '12px', marginBottom: '4px', color: 'var(--muted)' }}>
                  Account Role
                </label>
                <select value={newRole} onChange={(e) => setNewRole(e.target.value as any)}>
                  <option value="admin">Admin (Create/edit scrapers & manage users)</option>
                  <option value="viewer">Viewer (Read-only data access)</option>
                  {currentUser?.role === 'superadmin' && (
                    <option value="superadmin">SuperAdmin (Full system privileges)</option>
                  )}
                </select>
              </div>

              <button type="submit" className="btn primary" style={{ marginTop: '8px' }}>
                Create Account
              </button>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
