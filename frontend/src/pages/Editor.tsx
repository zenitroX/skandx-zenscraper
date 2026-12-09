import { useCallback, useEffect, useRef, useState } from 'react';
import {
  api,
  NO_PAGINATION,
  type DetailSpec,
  type FieldSpec,
  type LoginProfile,
  type Pagination,
  type Preview,
  type Proxy,
  type SiteInfo,
  type TemplateSpec,
  type TestResult,
} from '../api';
import { ResultsTable, Warnings } from '../components';
import { go } from '../App';
import SiteInfoCard from '../SiteInfoCard';
import FieldList from './FieldList';
import PagingCard, { guessUrlPattern } from './PagingCard';
import PickDialog, { type Candidate, type PickMessage } from './PickDialog';

/** Which page the editor is showing: the list (template URL) or a sample detail page */
type View = 'list' | 'detail';

export default function Editor({ templateId }: { templateId?: number }) {
  const [savedId, setSavedId] = useState(templateId);
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [listSelector, setListSelector] = useState<string | null>(null);
  const [fields, setFields] = useState<FieldSpec[]>([]);
  const [pagination, setPagination] = useState<Pagination>(NO_PAGINATION);
  const [detail, setDetail] = useState<DetailSpec | null>(null);
  const [waitFor, setWaitFor] = useState('');
  const [webhookUrl, setWebhookUrl] = useState('');
  const [schedule, setSchedule] = useState('');
  const [scheduleEnabled, setScheduleEnabled] = useState(false);
  const [loginProfileId, setLoginProfileId] = useState<number | null>(null);
  const [profiles, setProfiles] = useState<LoginProfile[]>([]);
  const [proxyId, setProxyId] = useState<number | null>(null);
  const [proxies, setProxies] = useState<Proxy[]>([]);
  const [dirty, setDirty] = useState(false);
  const [site, setSite] = useState<SiteInfo | null>(null);

  const [view, setView] = useState<View>('list');
  const [previews, setPreviews] = useState<Record<View, Preview | null>>({ list: null, detail: null });
  const [detailUrl, setDetailUrl] = useState('');
  const [previewLoading, setPreviewLoading] = useState(false);
  const [frameReady, setFrameReady] = useState(0);
  const [pick, setPick] = useState<PickMessage | null>(null);
  const [pickingButton, setPickingButton] = useState(false);
  const [urlTip, setUrlTip] = useState<string | null>(null);
  const [candidate, setCandidate] = useState<Candidate | null>(null);

  const [test, setTest] = useState<TestResult | null>(null);
  const [busy, setBusy] = useState<'test' | 'save' | 'run' | 'detail' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const frame = useRef<HTMLIFrameElement>(null);
  const preview = previews[view];

  const loadPreview = useCallback(
    async (which: View, target: string, profileId: number | null, viaProxy: number | null) => {
      setPreviewLoading(true);
      setError(null);
      setPick(null);
      try {
        const p = await api.preview(target, profileId, viaProxy);
        setPreviews((prev) => ({ ...prev, [which]: p }));
        if (which === 'list') setSite(p.site);
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setPreviewLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    api.listProfiles().then(setProfiles, () => {});
    api.listProxies().then(setProxies, () => {});
  }, []);

  // Load an existing template and show its page
  useEffect(() => {
    if (!templateId) return;
    api.getTemplate(templateId).then(
      (t) => {
        setName(t.name);
        setUrl(t.url);
        setListSelector(t.list_selector);
        setFields(t.fields);
        setPagination(t.pagination ?? NO_PAGINATION);
        setDetail(t.detail);
        setWaitFor(t.wait_for ?? '');
        setWebhookUrl(t.webhook_url ?? '');
        setSchedule(t.schedule ?? '');
        setScheduleEnabled(Boolean(t.schedule_enabled));
        setLoginProfileId(t.login_profile_id);
        setProxyId(t.proxy_id);
        loadPreview('list', t.url, t.login_profile_id, t.proxy_id);
      },
      (e) => setError(e.message),
    );
  }, [templateId, loadPreview]);

  // Messages from the picker inside the preview
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.source !== frame.current?.contentWindow || e.data?.source !== 'zenscrape') return;
      if (e.data.type === 'ready') setFrameReady((n) => n + 1);
      if (e.data.type === 'pick') setPick(e.data as PickMessage);
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, []);

  // A click while picking the Next / Load more button sets that, not a field
  useEffect(() => {
    if (!pick || !pickingButton) return;
    setPickingButton(false);
    setPick(null);
    setPaginationDirty({ ...pagination, next_selector: pick.unique });
    const href = pick.attrs.href && previews.list ? new URL(pick.attrs.href, previews.list.url).href : undefined;
    const pattern = pagination.type === 'next_button' ? guessUrlPattern(href) : null;
    setUrlTip(pattern);
  }, [pick]);

  // Keep the highlights in the preview in sync with the template
  const viewFields = view === 'list' ? fields : detail?.fields ?? [];
  const viewList = view === 'list' ? listSelector : null;
  useEffect(() => {
    frame.current?.contentWindow?.postMessage(
      { source: 'zenscrape-panel', type: 'config', listSelector: viewList, fields: viewFields, candidate },
      '*',
    );
  }, [viewList, viewFields, candidate, frameReady]);

  const edit = <T,>(setter: (v: T) => void) => (v: T) => {
    setter(v);
    setDirty(true);
    setSaved(false);
  };
  const setFieldsDirty = edit(setFields);
  const setListDirty = edit(setListSelector);
  const setPaginationDirty = edit(setPagination);
  const setDetailDirty = edit(setDetail);

  const allNames = [...fields, ...(detail?.fields ?? [])].map((f) => f.name);
  const linkFields = fields.filter((f) => f.attr === 'href');

  const addField = (field: FieldSpec, newList: string | null) => {
    if (view === 'detail' && detail) {
      setDetailDirty({ ...detail, fields: [...detail.fields, { ...field, scope: 'page' }] });
    } else {
      if (newList) setListDirty(newList);
      setFieldsDirty([...fields, field]);
    }
    setPick(null);
  };

  const spec = (): TemplateSpec => ({
    url: url.trim(),
    list_selector: listSelector,
    fields,
    login_profile_id: loginProfileId,
    proxy_id: proxyId,
    pagination,
    // A detail section without fields does nothing yet; leave it out until it has some
    detail: detail && (detail.fields.length || detail.strategy === 'bank_notice') ? detail : null,
    wait_for: waitFor.trim() || null,
    webhook_url: webhookUrl.trim() || null,
    schedule: schedule.trim() || null,
    schedule_enabled: scheduleEnabled,
  });

  // ---------- detail pages ----------

  /** Open a sample detail page: the first row's link, found with a quick test. */
  const openDetail = async (linkField: string) => {
    setBusy('detail');
    setError(null);
    try {
      let link = detailUrl;
      if (!link) {
        const result = await api.testTemplate({ ...spec(), pagination: NO_PAGINATION, detail: null });
        if (result.error) throw new Error(result.error);
        const value = result.rows.find((r) => typeof r[linkField] === 'string')?.[linkField];
        if (typeof value !== 'string') throw new Error(`The field '${linkField}' has no link on this page`);
        link = value;
        setDetailUrl(link);
      }
      setView('detail');
      if (previews.detail?.url !== link) await loadPreview('detail', link, loginProfileId, proxyId);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const addDetail = () => {
    const linkField = linkFields[0]?.name;
    if (!linkField) return;
    setDetailDirty({ link_field: linkField, fields: [], max_items: 50 });
    openDetail(linkField);
  };

  // ---------- test / save / run ----------

  const runTest = async () => {
    setBusy('test');
    setError(null);
    try {
      const result = await api.testTemplate(spec());
      setTest(result);
      if (result.site) setSite(result.site);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const save = async (): Promise<number | undefined> => {
    setError(null);
    try {
      const body = { ...spec(), name: name.trim() || hostname(url) };
      const t = savedId ? await api.updateTemplate(savedId, body) : await api.createTemplate(body);
      setName(t.name);
      setSavedId(t.id);
      setDirty(false);
      setSaved(true);
      // Update the address without remounting the editor
      if (!savedId) history.replaceState(null, '', `#/templates/${t.id}`);
      return t.id;
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const saveClicked = async () => {
    setBusy('save');
    await save();
    setBusy(null);
  };

  const runClicked = async () => {
    setBusy('run');
    const id = dirty || !savedId ? await save() : savedId;
    if (id) {
      try {
        const run = await api.startRun(id);
        go(`/runs/${run.id}`);
      } catch (e) {
        setError((e as Error).message);
      }
    }
    setBusy(null);
  };

  const canRun = url.trim() !== '' && fields.length > 0;
  const shownUrl = view === 'list' ? url : detailUrl;

  return (
    <div className="editor">
      <div className="editor-main">
        {detail && (
          <div className="view-tabs">
            <button className={view === 'list' ? 'on' : ''} onClick={() => setView('list')}>
              List page
            </button>
            <button className={view === 'detail' ? 'on' : ''} onClick={() => openDetail(detail.link_field)}>
              Detail page
            </button>
          </div>
        )}
        <form
          className="urlbar"
          onSubmit={(e) => {
            e.preventDefault();
            if (shownUrl.trim()) loadPreview(view, shownUrl.trim(), loginProfileId, proxyId);
          }}
        >
          <input
            className="url-input"
            placeholder={view === 'list' ? 'https://example.com/products' : 'Address of one detail page'}
            value={shownUrl}
            onChange={(e) => (view === 'list' ? edit(setUrl)(e.target.value) : setDetailUrl(e.target.value))}
            title={view === 'detail' ? 'A sample detail page; any of the list’s links works' : undefined}
          />
          <button className="btn primary" disabled={previewLoading || !shownUrl.trim()}>
            {previewLoading ? 'Loading…' : preview ? 'Reload' : 'Load page'}
          </button>
        </form>

        <div className="frame-wrap">
          {preview ? (
            <iframe
              ref={frame}
              key={preview.id}
              src={api.previewUrl(preview.id)}
              // No allow-same-origin: the copied page can't reach our API or cookies.
              sandbox="allow-scripts"
              title="Page preview"
            />
          ) : (
            <div className="frame-empty">
              {previewLoading || busy === 'detail' ? (
                <p>Opening the page in our browser…</p>
              ) : (
                <>
                  <h2>Enter a website address above</h2>
                  <p>The page opens here. Click any text, link or image to turn it into a field.</p>
                </>
              )}
            </div>
          )}
          {(previewLoading || busy === 'detail') && preview && <div className="frame-overlay">Loading…</div>}
        </div>

        {test && (
          <div className="test-panel">
            <div className="card-head">
              <h3>Test result: {test.rows.length} rows</h3>
              <button className="icon-btn" onClick={() => setTest(null)} aria-label="Close">
                ×
              </button>
            </div>
            {test.error && <div className="notice error">{test.error}</div>}
            <Warnings warnings={test.warnings} />
            {!test.error && <ResultsTable columns={detail?.strategy === 'bank_notice'
              ? [...new Set(test.rows.flatMap(Object.keys))] : allNames} rows={test.rows} />}
          </div>
        )}
      </div>

      <aside className="sidebar">
        {view === 'detail' && detail ? (
          <div className="notice info">
            <strong>Detail page.</strong> Click data on this page to add it to every row. It is collected from each
            row's own page. <button className="link-btn" onClick={() => setView('list')}>← Back to the list page</button>
          </div>
        ) : (
          <>
            <label className="label">
              Template name
              <input
                value={name}
                placeholder={url ? hostname(url) : 'My template'}
                onChange={(e) => edit(setName)(e.target.value)}
              />
            </label>

            <label className="label">
              Login
              <select
                value={loginProfileId ?? ''}
                onChange={(e) => {
                  const id = e.target.value ? Number(e.target.value) : null;
                  edit(setLoginProfileId)(id);
                  if (url.trim()) loadPreview('list', url.trim(), id, proxyId);
                }}
              >
                <option value="">No login (public page)</option>
                {profiles.map((p) => (
                  <option key={p.id} value={p.id} disabled={p.status === 'never'}>
                    {p.name}
                    {p.status === 'never' ? ' (not logged in yet)' : p.status === 'expired' ? ' (expired)' : ''}
                  </option>
                ))}
              </select>
            </label>
            <label className="label">
              Proxy
              <select
                value={proxyId ?? ''}
                onChange={(e) => {
                  const id = e.target.value ? Number(e.target.value) : null;
                  edit(setProxyId)(id);
                  if (url.trim()) loadPreview('list', url.trim(), loginProfileId, id);
                }}
              >
                <option value="">{proxyLabel(profiles.find((p) => p.id === loginProfileId)?.proxy_id, proxies)}</option>
                {proxies.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                    {p.last_check && !p.last_check.ok ? ' (last test failed)' : ''}
                  </option>
                ))}
              </select>
            </label>
            {profiles.find((p) => p.id === loginProfileId)?.status === 'expired' && (
              <div className="notice warn">
                This login has expired. <a href={`#/logins/${loginProfileId}/browser`}>Log in again</a>
              </div>
            )}
          </>
        )}

        {error && <div className="notice error">{error}</div>}

        {view === 'list' && site && (
          <SiteInfoCard key={site.final_url + site.load_ms} site={site} defaultOpen={site.verdict !== 'good'} />
        )}
        {view === 'list' && site?.login_wall && !loginProfileId && (
          <div className="notice info">
            This page needs a login. <a href="#/logins">Create a login</a>, then choose it above.
          </div>
        )}

        {pick && !pickingButton ? (
          <PickDialog
            pick={pick}
            listSelector={viewList}
            allowList={view === 'list'}
            takenNames={allNames}
            onCandidate={setCandidate}
            onAdd={addField}
            onParent={() =>
              frame.current?.contentWindow?.postMessage({ source: 'zenscrape-panel', type: 'select-parent' }, '*')
            }
            onCancel={() => setPick(null)}
          />
        ) : (
          preview &&
          !pickingButton &&
          view === 'list' && <div className="notice info">Click an element in the page to add it as a field.</div>
        )}

        {view === 'list' && listSelector !== null && (
          <div className="card">
            <div className="card-head">
              <h3>List mode</h3>
              <button className="btn small" onClick={() => setListDirty(null)}>
                Remove
              </button>
            </div>
            <p className="muted small">Each element matching this selector becomes one row.</p>
            <input className="mono" value={listSelector} onChange={(e) => setListDirty(e.target.value)} />
          </div>
        )}

        {view === 'list' ? (
          <>
            <FieldList title="Fields" fields={fields} listMode={listSelector !== null} onChange={setFieldsDirty} />

            <PagingCard
              pagination={pagination}
              picking={pickingButton}
              onChange={(p) => {
                setPaginationDirty(p);
                setUrlTip(null);
              }}
              onPick={() => {
                setPickingButton(!pickingButton);
                setPick(null);
              }}
            />
            {urlTip && (
              <div className="notice info">
                This button links to page numbers in the address. Using the address pattern is faster and more
                reliable.{' '}
                <button
                  className="link-btn"
                  onClick={() => {
                    setPaginationDirty({ ...pagination, type: 'url_pattern', url_pattern: urlTip });
                    setUrlTip(null);
                  }}
                >
                  Use {urlTip}
                </button>
              </div>
            )}

            <div className="card">
              <div className="card-head">
                <h3>Detail pages</h3>
                {detail && (
                  <button className="btn small" onClick={() => setDetailDirty(null)}>
                    Remove
                  </button>
                )}
              </div>
              {!detail ? (
                <>
                  <p className="muted small">
                    Open each row's own page (e.g. the product page) and collect more fields from it.
                  </p>
                  <button className="btn small" onClick={addDetail} disabled={!linkFields.length || busy !== null}>
                    {busy === 'detail' ? 'Opening…' : 'Add detail pages'}
                  </button>
                  {!linkFields.length && (
                    <p className="muted small">First add a field with the link to each item (extract: href).</p>
                  )}
                </>
              ) : (
                <>
                  {detail.strategy === 'bankeauctions' ? (
                    <label className="label">
                      Cities or districts (comma-separated)
                      <input
                        type="text"
                        defaultValue={(detail.bankeauctions_cities ?? []).join(', ')}
                        placeholder="All cities and districts in the selected state"
                        onBlur={(event) => {
                          const cities = [...new Set(event.target.value.split(',').map((city) => city.trim()).filter(Boolean))];
                          if (JSON.stringify(cities) !== JSON.stringify(detail.bankeauctions_cities ?? [])) {
                            setDetailDirty({ ...detail, bankeauctions_cities: cities });
                          }
                        }}
                      />
                    </label>
                  ) : (
                  <label className="label">
                    Link to follow
                    <select
                      value={detail.link_field}
                      onChange={(e) => {
                        setDetailDirty({ ...detail, link_field: e.target.value });
                        setDetailUrl('');
                      }}
                    >
                      {linkFields.map((f) => (
                        <option key={f.name} value={f.name}>
                          {f.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  )}
                  <label className="check">
                    Open at most
                    <input
                      type="number"
                      className="num-input"
                      min={1}
                      max={detail.strategy === 'bank_notice' ? 25 : 5000}
                      value={detail.max_items}
                      onChange={(e) =>
                        setDetailDirty({ ...detail, max_items: Math.max(1, Math.min(detail.strategy === 'bank_notice' ? 25 : 5000, Number(e.target.value) || 1)) })
                      }
                    />
                    {detail.strategy === 'bank_notice' ? 'notices' : 'pages'}
                  </label>
                  {detail.strategy !== 'bank_notice' && <p className="small">
                    {detail.fields.length
                      ? `${detail.fields.length} field${detail.fields.length > 1 ? 's' : ''} from each detail page`
                      : 'No detail fields yet.'}
                  </p>}
                  {detail.strategy !== 'bankeauctions' && detail.strategy !== 'bank_notice' && <button className="btn small primary" onClick={() => openDetail(detail.link_field)} disabled={busy !== null}>
                    {busy === 'detail' ? 'Opening…' : 'Edit detail page fields'}
                  </button>}
                </>
              )}
            </div>

            <details className="card advanced">
              <summary>Automation &amp; Schedule</summary>
              <label className="check" style={{ marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                <input
                  type="checkbox"
                  checked={scheduleEnabled}
                  onChange={(e) => edit(setScheduleEnabled)(e.target.checked)}
                />
                Enable automated schedule
              </label>
              {scheduleEnabled && (
                <label className="label">
                  Frequency (e.g. <code>1h</code>, <code>6h</code>, <code>24h</code>, <code>daily</code>, or cron <code>0 8 * * *</code>)
                  <input
                    value={schedule}
                    onChange={(e) => edit(setSchedule)(e.target.value)}
                    placeholder="e.g. 6h or 0 9 * * *"
                  />
                </label>
              )}
              <label className="label" style={{ marginTop: 8 }}>
                Webhook URL (POST payload on run completion/failure)
                <input
                  type="url"
                  value={webhookUrl}
                  onChange={(e) => edit(setWebhookUrl)(e.target.value)}
                  placeholder="https://example.com/api/webhook"
                />
              </label>
            </details>

            <details className="card advanced">
              <summary>Advanced</summary>
              <label className="label">
                Wait for this element before scraping
                <input
                  className="mono"
                  value={waitFor}
                  onChange={(e) => edit(setWaitFor)(e.target.value)}
                  placeholder="e.g. .product-list (for slow sites)"
                />
              </label>
            </details>
          </>
        ) : (
          detail && (
            <FieldList
              title="Detail page fields"
              fields={detail.fields}
              listMode={false}
              onChange={(f) => setDetailDirty({ ...detail, fields: f })}
            />
          )
        )}

        <div className="sidebar-actions">
          <button className="btn" onClick={runTest} disabled={!canRun || busy !== null}>
            {busy === 'test' ? 'Testing…' : 'Test'}
          </button>
          <button className="btn" onClick={saveClicked} disabled={!canRun || busy !== null}>
            {busy === 'save' ? 'Saving…' : saved && !dirty ? 'Saved ✓' : 'Save'}
          </button>
          <button className="btn primary" onClick={runClicked} disabled={!canRun || busy !== null}>
            {busy === 'run' ? 'Starting…' : 'Save & run'}
          </button>
        </div>
        {savedId && (
          <a href={`#/templates/${savedId}/runs`} className="small">
            View past runs →
          </a>
        )}
      </aside>
    </div>
  );
}

function proxyLabel(loginProxyId: number | null | undefined, proxies: Proxy[]): string {
  const viaLogin = proxies.find((p) => p.id === loginProxyId);
  return viaLogin ? `Same as the login (${viaLogin.name})` : "No proxy (this server's IP)";
}

function hostname(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return 'Untitled';
  }
}
