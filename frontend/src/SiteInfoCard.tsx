import { useState } from 'react';
import type { SiteInfo } from './api';

const VERDICT = {
  good: { label: 'Ready to scrape', cls: 'done' },
  warning: { label: 'Works, with caution', cls: 'warning' },
  blocked: { label: 'Blocked', cls: 'failed' },
} as const;

/** "Site info" box: what we learned about the target site while loading it. */
export default function SiteInfoCard({ site, defaultOpen = false }: { site: SiteInfo; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const verdict = VERDICT[site.verdict];
  const host = hostOf(site.final_url);

  const rows: [string, React.ReactNode][] = [
    ['HTTP status', site.status ?? '—'],
    ['Final address', <span className="break">{site.final_url}</span>],
    ['Redirects', site.redirects.length ? site.redirects.length : 'None'],
    ['Load time', `${(site.load_ms / 1000).toFixed(1)}s`],
    ['Page size', site.html_kb === null ? '—' : site.html_kb < 1 ? 'Under 1 KB HTML' : `${Math.round(site.html_kb)} KB HTML`],
    ['Server', site.server ?? '—'],
    ['Bot protection', list(site.protection, 'None detected')],
    ['CAPTCHA', list(site.captcha, 'None')],
    ['Login form', site.login_wall ? 'Yes, login required' : site.password_field ? 'Yes (optional)' : 'No'],
    ['Built with JavaScript', site.js_rendered === null ? 'Unknown' : site.js_rendered ? 'Yes' : 'No, plain HTML'],
    ['Technology', list(site.generator ? [...site.tech, site.generator] : site.tech, 'Not recognised')],
    ['Language', site.lang ?? '—'],
    ['robots.txt', robotsText(site)],
    ['Pagination', list(site.pagination, 'None found')],
    ['Structured data', list(site.structured_data, 'None')],
    ['Cookie banner', site.cookie_banner ? 'Yes' : 'No'],
    [
      'Page contents',
      `${site.stats.elements} elements · ${site.stats.links} links · ${site.stats.images} images · ${site.stats.forms} forms`,
    ],
  ];

  return (
    <div className={`card site-info ${site.verdict}`}>
      <div className="card-head">
        <h3>Site info · {host}</h3>
        <span className={`badge ${verdict.cls}`}>{verdict.label}</span>
      </div>
      <ul className="site-notes">
        {site.notes.map((n) => (
          <li key={n}>{n}</li>
        ))}
      </ul>
      <button type="button" className="link-btn" onClick={() => setOpen(!open)}>
        {open ? 'Hide details ▴' : 'Show all details ▾'}
      </button>
      {open && (
        <dl className="site-details">
          {rows.map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function list(items: string[], empty: string) {
  return items.length ? items.join(', ') : <span className="muted">{empty}</span>;
}

function robotsText(site: SiteInfo) {
  const r = site.robots;
  if (!r || r.found === null) return <span className="muted">Could not check</span>;
  if (!r.found) return 'No robots.txt (no rules)';
  return r.allowed ? 'Allows this page' : 'Asks crawlers not to visit this page';
}

function hostOf(url: string) {
  try {
    return new URL(url).hostname;
  } catch {
    return url;
  }
}
