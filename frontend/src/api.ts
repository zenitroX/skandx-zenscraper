export interface FieldSpec {
  name: string;
  selector: string;
  attr: string; // "text", "html", or an attribute name
  multiple: boolean;
  scope: 'item' | 'page';
  transform: 'none' | 'number' | 'integer' | 'regex' | 'india_datetime';
  pattern?: string | null;
}

export interface Pagination {
  type: 'none' | 'next_button' | 'url_pattern' | 'infinite_scroll' | 'load_more';
  next_selector: string | null;
  url_pattern: string | null;
  max_pages: number;
}

export const NO_PAGINATION: Pagination = { type: 'none', next_selector: null, url_pattern: null, max_pages: 5 };

export interface DetailSpec {
  link_field: string;
  strategy?: 'direct' | 'bankeauctions' | 'bank_notice';
  baanknet_catalog?: boolean;
  notice_detail_selector?: string | null;
  bankeauctions_state?: 'tamil_nadu' | null;
  bankeauctions_region?: {
    filter_value: string;
    expected_state: string;
    districts: string[];
    state_aliases?: string[];
  } | null;
  resume_batches?: boolean;
  bankeauctions_cities?: string[];
  fields: FieldSpec[];
  max_items: number;
}

export interface TemplateSpec {
  url: string;
  list_selector: string | null;
  fields: FieldSpec[];
  login_profile_id: number | null;
  proxy_id: number | null;
  pagination: Pagination;
  detail: DetailSpec | null;
  wait_for: string | null;
  webhook_url?: string | null;
  schedule?: string | null;
  schedule_enabled?: boolean;
}

export interface ProxyCheck {
  ok: boolean;
  ip?: string;
  country?: string;
  city?: string;
  org?: string | null;
  timezone?: string;
  datacenter?: boolean;
  error?: string;
  checked_at: string;
}

export interface Proxy {
  id: number;
  name: string;
  server: string;
  username: string | null;
  has_password: boolean;
  timezone: string | null;
  locale: string | null;
  last_check: ProxyCheck | null;
  created_at: string;
}

export interface ProxyInput {
  name: string;
  server: string;
  username: string | null;
  password?: string | null; // omit to keep the saved password
  timezone: string | null;
  locale: string | null;
}

/** What we learned about a site while loading it (see backend siteinfo.py). */
export interface SiteInfo {
  requested_url: string;
  final_url: string;
  redirects: string[];
  status: number | null;
  load_ms: number;
  html_kb: number | null;
  server: string | null;
  title: string | null;
  lang: string | null;
  protection: string[];
  captcha: string[];
  blocked: boolean;
  blocked_reason: string | null;
  login_wall: boolean;
  password_field: boolean;
  js_rendered: boolean | null;
  tech: string[];
  generator: string | null;
  structured_data: string[];
  pagination: string[];
  cookie_banner: boolean;
  meta_robots: string | null;
  stats: { elements: number; links: number; images: number; forms: number; iframes: number; text_chars: number };
  robots: { url: string; found: boolean | null; allowed: boolean | null } | null;
  verdict: 'good' | 'warning' | 'blocked';
  notes: string[];
  notice_batch?: { total: number; checked: number; remaining: number; attempted: number; failed: number };
}

export interface LoginProfile {
  id: number;
  name: string;
  start_url: string;
  status: 'never' | 'ok' | 'expired';
  cookie_count: number;
  proxy_id: number | null;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
}

export interface Template extends TemplateSpec {
  id: number;
  name: string;
  next_run_at?: string | null;
  created_at: string;
  updated_at: string;
}

export type Row = Record<string, unknown>;

export interface Run {
  id: number;
  template_id: number;
  status: 'pending' | 'running' | 'done' | 'failed';
  warnings: string[];
  error: string | null;
  row_count: number | null;
  created_at: string;
  finished_at: string | null;
  attempts: number | null;
  progress: string | null;
}

export interface RunDetail extends Run {
  spec: TemplateSpec;
  rows: Row[] | null;
  site: SiteInfo | null;
}

export interface Preview {
  id: string;
  url: string;
  title: string;
  site: SiteInfo;
}

export interface TestResult {
  rows: Row[];
  warnings: string[];
  site: SiteInfo | null;
  error: string | null;
}

async function requestResponse(method: string, path: string, body?: unknown): Promise<Response> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const apiKey = localStorage.getItem('zs_api_key');
  if (apiKey) headers['Authorization'] = `Bearer ${apiKey}`;
  const res = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await errorMessage(res));
  return res;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await requestResponse(method, path, body);
  return res.status === 204 ? (undefined as T) : res.json();
}

async function errorMessage(res: Response): Promise<string> {
  try {
    const { detail } = await res.json();
    if (typeof detail === 'string') return detail;
    // FastAPI validation errors: [{loc, msg}, ...]
    if (Array.isArray(detail)) return detail.map((d) => `${d.loc.slice(1).join('.')}: ${d.msg}`).join('; ');
  } catch {
    // fall through
  }
  return `Request failed (HTTP ${res.status})`;
}

export interface User {
  id: number;
  username: string;
  email: string;
  role: 'superadmin' | 'admin' | 'viewer';
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface SystemMetrics {
  cpu_load_1m: number;
  cpu_load_5m: number;
  cpu_load_15m: number;
  memory_total_mb: number;
  memory_used_mb: number;
  memory_free_mb: number;
  memory_percent: number;
  swap_total_mb: number;
  swap_used_mb: number;
  disk_total_gb: number;
  disk_used_gb: number;
  disk_free_gb: number;
  disk_percent: number;
  uptime_seconds: number;
}

export interface BrowserMetrics {
  channel: string | null;
  version: string | null;
  user_agent: string | null;
  interactive_slots_total: number;
  interactive_slots_in_use: number;
  batch_slots_total: number;
  batch_slots_in_use: number;
  active_live_sessions: number;
}

export interface ScraperMetrics {
  total_templates: number;
  scheduled_templates: number;
  total_runs: number;
  runs_done: number;
  runs_failed: number;
  runs_running: number;
  success_rate_percent: number;
  total_rows_extracted: number;
}

export interface ProxyMetrics {
  total_proxies: number;
  healthy_proxies: number;
  failing_proxies: number;
}

export interface AdminMetrics {
  system: SystemMetrics;
  browser: BrowserMetrics;
  scraper: ScraperMetrics;
  proxy: ProxyMetrics;
  active_runs: {
    id: number;
    template_id: number;
    template_name: string;
    progress: string;
    attempts: number;
    created_at: string | null;
  }[];
}

export const api = {
  // Auth
  login: (username: string, password: string) =>
    request<{ token: string; user: User }>('POST', '/api/auth/login', { username, password }),
  getMe: () => request<User>('GET', '/api/auth/me'),
  changePassword: (old_password: string, new_password: string) =>
    request<void>('POST', '/api/auth/change-password', { old_password, new_password }),

  // SuperAdmin Control & Metrics
  getAdminMetrics: () => request<AdminMetrics>('GET', '/api/admin/metrics'),
  listUsers: () => request<User[]>('GET', '/api/admin/users'),
  createUser: (u: { username: string; email: string; password: string; role: string }) =>
    request<User>('POST', '/api/admin/users', u),
  deleteUser: (id: number) => request<void>('DELETE', `/api/admin/users/${id}`),
  cancelRun: (id: number) => request<{ status: string; message: string }>('POST', `/api/admin/runs/${id}/cancel`),
  cleanupSnapshots: () => request<{ ok: boolean; removed_count: number }>('POST', '/api/admin/cleanup-snapshots'),

  preview: (url: string, loginProfileId: number | null, proxyId: number | null) =>
    request<Preview>('POST', '/api/preview', { url, login_profile_id: loginProfileId, proxy_id: proxyId }),
  previewUrl: (id: string) => `/api/preview/${id}`,

  listTemplates: () => request<Template[]>('GET', '/api/templates'),
  getTemplate: (id: number) => request<Template>('GET', `/api/templates/${id}`),
  createTemplate: (t: TemplateSpec & { name: string }) => request<Template>('POST', '/api/templates', t),
  updateTemplate: (id: number, t: TemplateSpec & { name: string }) =>
    request<Template>('PUT', `/api/templates/${id}`, t),
  deleteTemplate: (id: number) => request<void>('DELETE', `/api/templates/${id}`),
  testTemplate: (spec: TemplateSpec) => request<TestResult>('POST', '/api/templates/test', spec),

  listRecentRuns: () => request<Run[]>('GET', '/api/runs'),
  listRuns: (templateId: number) => request<Run[]>('GET', `/api/templates/${templateId}/runs`),
  startRun: (templateId: number) => request<Run>('POST', `/api/templates/${templateId}/runs`),
  getRun: (id: number) => request<RunDetail>('GET', `/api/runs/${id}`),
  exportRun: async (id: number, format: 'json' | 'csv') => (await requestResponse('GET', `/api/runs/${id}/export?format=${format}`)).blob(),

  listProfiles: () => request<LoginProfile[]>('GET', '/api/login-profiles'),
  createProfile: (p: { name: string; start_url: string; proxy_id: number | null }) =>
    request<LoginProfile>('POST', '/api/login-profiles', p),
  updateProfile: (id: number, p: { name: string; start_url: string; proxy_id: number | null }) =>
    request<LoginProfile>('PUT', `/api/login-profiles/${id}`, p),
  deleteProfile: (id: number) => request<void>('DELETE', `/api/login-profiles/${id}`),
  importCookies: (id: number, cookies: unknown[]) =>
    request<LoginProfile>('POST', `/api/login-profiles/${id}/cookies`, cookies),
  startLoginSession: (profileId: number) =>
    request<{ id: string; profile_id: number }>('POST', `/api/login-profiles/${profileId}/session`),
  saveLoginSession: (sessionId: string) => request<LoginProfile>('POST', `/api/login-sessions/${sessionId}/save`),
  closeLoginSession: (sessionId: string) => request<void>('DELETE', `/api/login-sessions/${sessionId}`),
  listProxies: () => request<Proxy[]>('GET', '/api/proxies'),
  createProxy: (p: ProxyInput) => request<Proxy>('POST', '/api/proxies', p),
  updateProxy: (id: number, p: ProxyInput) => request<Proxy>('PUT', `/api/proxies/${id}`, p),
  deleteProxy: (id: number) => request<void>('DELETE', `/api/proxies/${id}`),
  checkProxy: (id: number) => request<Proxy>('POST', `/api/proxies/${id}/check`),

  loginSocketUrl: (sessionId: string) =>
    `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/login-sessions/${sessionId}/ws`,
};
