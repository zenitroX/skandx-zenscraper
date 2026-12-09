import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { api, NO_PAGINATION, type FieldSpec, type Template } from '../api';
import { formatDate } from '../components';
import { go } from '../App';

function detailValue(label: string) {
  return `xpath=//div[contains(concat(' ', normalize-space(@class), ' '), ' detl-left ') and normalize-space(.)="${label} :"]/following-sibling::div[1]`;
}

function presetField(name: string, selector: string, attr = 'text', transform: FieldSpec['transform'] = 'none'): FieldSpec {
  return { name, selector, attr, transform, scope: 'page', multiple: false };
}

const skandxFields = [
  presetField('auction_id', detailValue('Event No.')),
  presetField('bank_name', detailValue('Event Bank/Organisation Name')),
  presetField('property_title', 'h1'),
  presetField('property_description', detailValue('Property Description')),
  presetField('property_type', detailValue('Property Sub Category')),
  presetField('reserve_price', detailValue('Reserve Price'), 'text', 'number'),
  presetField('emd', detailValue('EMD Amount'), 'text', 'number'),
  presetField('submission_date', detailValue('Offer (First Round Quote) Submission Last Date')),
  presetField('auction_date', detailValue('Auction Start Date and Time'), 'text', 'india_datetime'),
  presetField('source_listing_url', 'link[rel="canonical"]', 'href'),
  presetField('source_pdf_url', 'a.b_download[href$=".pdf" i]', 'href'),
  presetField('auction_documents_url', 'a.b_download[href]', 'href'),
];

const bankeauctionsBulkFields = [
  presetField('auction_id', 'td:nth-child(2)'),
  presetField('location', 'td:nth-child(5)'),
  presetField('submission_date', 'td:nth-child(6)'),
  presetField('index_reserve_price', 'td:nth-child(7)'),
  presetField('index_emd', 'td:nth-child(8)'),
  presetField('source_property_id', 'td:nth-child(11)'),
  presetField('source_category', 'td:nth-child(13)'),
  presetField('source_subcategory', 'td:nth-child(14)'),
].map((field): FieldSpec => ({ ...field, scope: 'item' }));

const bulkTemplateName = 'SKANDX Bankeauctions Tamil Nadu';

const noticeSources = [
  { name: 'State Bank of India', url: 'https://sbi.bank.in/web/sbi-in-the-news/auction-notices/sarfaesi-and-others', selector: "table td li.cont-text-li a[href*=\"/documents/39129/\"]:is([href*=\"sale+notice\" i], [href*=\"sale_notice\" i], [href*=\"sale%20notice\" i])" },
  { name: 'Canara Bank', url: 'https://canarabank.com/eauction' },
  { name: 'Indian Overseas Bank', url: 'https://www.iob.in/Tender_Eauction' },
  { name: 'Bankeauctions (C1 India)', url: 'https://www.bankeauctions.com/' },
];

export default function TemplateList({ notices = false, readOnly = false }: { notices?: boolean; readOnly?: boolean }) {
  const [templates, setTemplates] = useState<Template[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);

  const [creatingPreset, setCreatingPreset] = useState(false);

  const importInput = useRef<HTMLInputElement>(null);
  const [importing, setImporting] = useState(false);

  async function importTemplate(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = '';
    if (!file) return;

    setError(null);
    setImporting(true);
    try {
      if (file.size > 256 * 1024) throw new Error('Choose a JSON template smaller than 256 KB.');
      let data;
      try {
        data = JSON.parse((await file.text()).replace(/^\uFEFF/, ''));
      } catch {
        throw new Error('This file is not valid JSON.');
      }
      if (!data || typeof data.name !== 'string' || !data.name.trim()
        || typeof data.url !== 'string' || !data.url.trim()
        || !Array.isArray(data.fields) || !data.fields.length) {
        throw new Error('The JSON must contain one template with a name, URL, and at least one field.');
      }

      if ((data.detail?.strategy === 'bank_notice') !== notices) {
        throw new Error('Import this file from its matching tool in the navigation.');
      }
      const template = await api.createTemplate({
        name: data.name.trim(),
        url: data.url,
        fields: data.fields,
        list_selector: data.list_selector ?? null,
        wait_for: data.wait_for ?? null,
        pagination: data.pagination ?? NO_PAGINATION,
        detail: data.detail ?? null,
        login_profile_id: null,
        proxy_id: null,
        schedule: null,
        schedule_enabled: false,
        webhook_url: null,
      });
      go(`/templates/${template.id}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setImporting(false);
    }
  }

  async function createSkandxPreset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const url = new URL(String(new FormData(event.currentTarget).get('auctionUrl')));
    if (url.protocol !== 'https:' || !['bankeauctions.com', 'www.bankeauctions.com'].includes(url.host)
      || url.username || url.password || !/^\/[a-z0-9-]+-\d+\/?$/i.test(url.pathname)) {
      setError('Enter the HTTPS URL of a Bankeauctions auction detail page.');
      return;
    }
    setCreatingPreset(true);
    try {
      const spec = {
        url: url.href, list_selector: null, fields: skandxFields, login_profile_id: null,
        proxy_id: null, pagination: NO_PAGINATION, detail: null, wait_for: '.detl-left',
      };
      const result = await api.testTemplate(spec);
      const row = result.rows[0];
      if (!row?.auction_id || !row.source_listing_url || !row.auction_date) {
        throw new Error('Could not verify the event number, source link, and auction start on this page.');
      }
      const template = await api.createTemplate({ ...spec, name: `SKANDX auction ${row.auction_id}` });
      go(`/templates/${template.id}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setCreatingPreset(false);
    }
  }

  async function createBulkPreset() {
    const existing = templates?.find((template) => template.name === bulkTemplateName
      && template.detail?.strategy === 'bankeauctions' && template.detail.bankeauctions_state === 'tamil_nadu' && template.detail.resume_batches);
    if (existing) {
      go(`/templates/${existing.id}`);
      return;
    }
    setError(null);
    setCreatingPreset(true);
    try {
      const template = await api.createTemplate({
        name: bulkTemplateName, url: 'https://www.bankeauctions.com/',
        list_selector: 'tbody tr:has(td:nth-child(14))', fields: bankeauctionsBulkFields,
        login_profile_id: null, proxy_id: null, wait_for: 'tbody tr:has(td:nth-child(14)) td:nth-child(2)',
        pagination: { ...NO_PAGINATION, type: 'next_button', next_selector: '.dataTables_paginate .next:not(.disabled)', max_pages: 2 },
        detail: {
          strategy: 'bankeauctions', bankeauctions_state: 'tamil_nadu', resume_batches: true, link_field: 'detail_target', max_items: 25,
          fields: [
            presetField('detail_auction_id', detailValue('Event No.')),
            ...skandxFields.filter((field) => field.name !== 'auction_id' && field.name !== 'submission_date'),
          ],
        },
      });
      go(`/templates/${template.id}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setCreatingPreset(false);
    }
  }

  async function createNoticeSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const source = noticeSources[Number(new FormData(event.currentTarget).get('source'))];
    if (!source) return;
    if (templates?.some((template) => template.url === source.url && template.detail?.strategy === 'bank_notice')) {
      setError('This bank notice source is already saved.');
      return;
    }
    setCreatingPreset(true);
    setError(null);
    try {
      const template = await api.createTemplate({
        name: source.name + ' notices',
        url: source.url,
        wait_for: source.selector ?? null,
        list_selector: source.selector ?? 'a[href]',
        fields: [
          { ...presetField('notice_url', ':scope', 'href'), scope: 'item' },
          { ...presetField('notice_title', ':scope'), scope: 'item' },
        ],
        pagination: NO_PAGINATION,
        login_profile_id: null,
        proxy_id: null,
        detail: { strategy: 'bank_notice', link_field: 'notice_url', fields: [], max_items: 10 },
      });
      go('/templates/' + template.id);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setCreatingPreset(false);
    }
  }

  const visibleTemplates = templates?.filter((template) => (template.detail?.strategy === 'bank_notice') === notices);
  const load = () => api.listTemplates().then(setTemplates, (e) => setError(e.message));
  useEffect(() => {
    load();
  }, []);

  const run = async (t: Template) => {
    try {
      const r = await api.startRun(t.id);
      go(`/runs/${r.id}`);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const remove = async (t: Template) => {
    if (confirmDelete !== t.id) return setConfirmDelete(t.id);
    setConfirmDelete(null);
    try {
      await api.deleteTemplate(t.id);
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>{notices ? 'Bank Notice Crawler' : 'Website Templates'}</h1>
        {!readOnly && <><input ref={importInput} type="file" accept=".json,application/json" hidden onChange={importTemplate} />
        <button className="btn primary" type="button" disabled={importing}
          onClick={() => importInput.current?.click()}>
          {importing ? 'Importing template...' : 'Import template'}
        </button></>}
      </div>
      {!readOnly && (notices ? <form className="notice" onSubmit={createNoticeSource} style={{ marginBottom: 16 }}>
        <p>Choose a public bank auction page to collect PDF and image notices. Use the saved source to test, run, or schedule collection.</p>
        <label>Source{' '}
          <select name="source">
            {noticeSources.map((source, index) => <option key={source.url} value={index}>{source.name}</option>)}
          </select>
        </label>{' '}
        <button className="btn primary small" disabled={creatingPreset || templates === null}>Add source</button>
      </form> : <>
      <div className="notice" style={{ marginBottom: 12 }}>
        <strong>SKANDX Bankeauctions Tamil Nadu</strong>
        <p>Find upcoming auctions across Tamil Nadu and verify property addresses before exporting.</p>
        <button className="btn primary small" onClick={createBulkPreset} disabled={creatingPreset || templates === null}>
          Open bulk template
        </button>
      </div>
      <details className="notice" style={{ marginBottom: 16 }}>
        <summary>SKANDX Bankeauctions preset</summary>
        <p>Use an auction detail URL to extract the event number, prices, auction start, and source links.</p>
        <form onSubmit={createSkandxPreset}>
          <label>
            Auction detail URL
            <input name="auctionUrl" type="url" required placeholder="https://www.bankeauctions.com/?" />
          </label>{' '}
          <button className="btn primary small" disabled={creatingPreset}>
            {creatingPreset ? 'Checking auction?' : 'Create template'}
          </button>
        </form>
      </details></>)}
      {error && <div className="notice error" role="alert">{error}</div>}
      {templates === null ? (
        <p className="muted">Loading…</p>
      ) : !visibleTemplates?.length ? (
        <div className="empty">
          <h2>{notices ? 'No notice sources yet' : 'No templates yet'}</h2>
          {!notices && !readOnly && <><p>Open a website, click the data you want, and save it as a reusable template.</p>
          <a href="#/templates/new" className="btn primary">
            Create your first template
          </a></>}
        </div>
      ) : (
        <div className="table-wrap">
          <table className="list">
            <thead>
              <tr>
                <th>Name</th>
                <th>Target</th>
                <th>Type</th>
                <th>Fields</th>
                <th>Updated</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {visibleTemplates.map((t) => (
                <tr key={t.id}>
                  <td>
                    <a href={`#/templates/${t.id}${readOnly ? '/runs' : ''}`} className="strong">
                      {t.name}
                    </a>
                    {t.schedule_enabled && t.schedule && (
                      <span className="badge" style={{ marginLeft: 8, background: '#eff6ff', color: '#1d4ed8', fontSize: 11 }} title={`Next run: ${t.next_run_at ? formatDate(t.next_run_at) : 'pending'}`}>
                        🕒 {t.schedule}
                      </span>
                    )}
                    {t.webhook_url && (
                      <span className="badge" style={{ marginLeft: 6, background: '#f3f4f6', color: '#374151', fontSize: 11 }} title={`Webhook: ${t.webhook_url}`}>
                        ⚡ Webhook
                      </span>
                    )}
                  </td>
                  <td className="url-cell" title={t.url}>
                    {t.url}
                  </td>
                  <td>{notices ? 'Bank notice' : t.list_selector ? 'List' : 'Single page'}</td>
                  <td>{t.fields.length}</td>
                  <td className="muted">{formatDate(t.updated_at)}</td>
                  <td className="actions">
                    {!readOnly && <button className="btn primary small" onClick={() => run(t)}>
                      Run
                    </button>}
                    <a href={`#/templates/${t.id}/runs`} className="btn small">
                      Runs
                    </a>
                    {!readOnly && <><a href={`#/templates/${t.id}`} className="btn small">
                      Edit
                    </a>
                    <button className="btn small danger" onClick={() => remove(t)} onBlur={() => setConfirmDelete(null)}>
                      {confirmDelete === t.id ? 'Confirm delete' : 'Delete'}
                    </button></>}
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
