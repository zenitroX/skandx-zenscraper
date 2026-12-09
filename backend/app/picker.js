// Zenscrape click-to-select picker. Injected into page snapshots shown in the
// control panel; talks to the panel with postMessage.
//
// Our own UI lives in custom <zs-*> elements attached to <html>, outside
// <body>, so it never changes the selectors computed for the page's elements.
(() => {
  'use strict';

  const send = (msg) => parent.postMessage({ source: 'zenscrape', ...msg }, '*');
  const MAX_BOXES = 400;
  let config = { listSelector: null, fields: [], candidate: null };

  // ---------- selector generation ----------

  // Classes that look generated or state-dependent make brittle selectors.
  const UNSTABLE_CLASS = /(^|[-_])(active|hover|focus|focused|selected|open|current|visible|hidden)$|\d{3,}|^(css|sc|jsx|svelte)-|^_|__[A-Za-z0-9]{5,}$/;
  const stableClasses = (el) =>
    [...el.classList].filter((c) => c.length < 40 && !UNSTABLE_CLASS.test(c)).slice(0, 3);
  const stableId = (id) => id && id.length < 50 && !/\d{3,}/.test(id);

  const segment = (el, withNth) => {
    let s = CSS.escape(el.localName) + stableClasses(el).map((c) => '.' + CSS.escape(c)).join('');
    if (withNth && el.parentElement) {
      const same = [...el.parentElement.children].filter((c) => c.localName === el.localName);
      if (same.length > 1) s += `:nth-of-type(${same.indexOf(el) + 1})`;
    }
    return s;
  };

  // Path segments from just below `root` down to `el`.
  const pathParts = (el, root, withNth) => {
    const parts = [];
    for (let cur = el; cur && cur !== root && cur !== document.documentElement; cur = cur.parentElement) {
      if (withNth && stableId(cur.id)) {
        parts.unshift('#' + CSS.escape(cur.id));
        break;
      }
      parts.unshift(segment(cur, withNth));
    }
    return parts;
  };

  // Shortest trailing part of the path that satisfies `ok`.
  const shortest = (parts, ok) => {
    for (let k = 1; k <= parts.length; k++) {
      const sel = parts.slice(-k).join(' > ');
      if (ok(sel)) return sel;
    }
    return null;
  };

  const qsa = (root, sel) => {
    try {
      return [...root.querySelectorAll(sel)];
    } catch {
      return [];
    }
  };

  // A selector that matches exactly `el` inside `root` (document or a list item).
  const uniqueSelector = (el, root) => {
    const ok = (sel) => {
      const m = qsa(root, sel);
      return m.length === 1 && m[0] === el;
    };
    return shortest(pathParts(el, root, false), ok) || shortest(pathParts(el, root, true), ok)
      || pathParts(el, root, true).join(' > ');
  };

  // A selector that matches `el` and every element structurally like it.
  const similarSelector = (el) => {
    const parts = pathParts(el, document, false);
    const target = qsa(document, parts.join(' > '));
    const sameSet = (sel) => {
      const m = qsa(document, sel);
      return m.length === target.length && m.every((x) => target.includes(x));
    };
    const selector = shortest(parts, sameSet) || parts.join(' > ');
    return { selector, matches: target };
  };

  // Find the repeating "card" that each similar element lives in: the highest
  // ancestor whose similar-selector puts every match in a different card.
  // Cards may outnumber matches (e.g. some products have no price).
  const findList = (el, matches) => {
    if (matches.length < 2) return null;
    let best = null;
    // Start at the element itself: in a list of plain items (<li>Entry</li>) it is the card
    for (let anc = el; anc && anc !== document.body; anc = anc.parentElement) {
      const { selector, matches: containers } = similarSelector(anc);
      if (containers.length < 2 || safeClosest(el, selector) !== anc) continue;
      const owners = new Set(matches.map((m) => safeClosest(m, selector)));
      if (owners.size === matches.length && !owners.has(null)) best = { selector, anc, count: containers.length };
    }
    if (!best) return null;
    return {
      selector: best.selector,
      count: best.count,
      relative: best.anc === el ? ':scope' : uniqueSelector(el, best.anc),
    };
  };

  // ---------- describing the clicked element ----------

  const describe = (el) => {
    const attrs = {};
    for (const { name, value } of el.attributes) {
      if (name !== 'style') attrs[name] = value.slice(0, 300);
    }
    const similar = similarSelector(el);
    const pick = {
      type: 'pick',
      tag: el.localName,
      text: (el.innerText || el.textContent || '').trim().slice(0, 300),
      attrs,
      unique: uniqueSelector(el, document),
      similar: { selector: similar.selector, count: similar.matches.length },
      list: findList(el, similar.matches),
      inList: null,
    };
    const listSel = config.listSelector;
    const item = listSel && safeClosest(el, listSel);
    if (item) {
      const relative = item === el ? ':scope' : uniqueSelector(el, item);
      const items = qsa(document, listSel);
      pick.inList = {
        relative,
        found: relative === ':scope' ? items.length : items.filter((i) => qsa(i, relative).length > 0).length,
        total: items.length,
      };
    }
    return pick;
  };

  const safeClosest = (el, sel) => {
    try {
      return el.closest(sel);
    } catch {
      return null;
    }
  };

  // ---------- highlighting ----------

  const style = document.createElement('style');
  style.textContent = `
    zs-layer { position: absolute; top: 0; left: 0; width: 0; height: 0; z-index: 2147483647; pointer-events: none; display: block; }
    zs-box { position: absolute; box-sizing: border-box; display: block; pointer-events: none; border-radius: 2px; }
    zs-box.hover { outline: 2px solid #2563eb; background: rgba(37, 99, 235, 0.12); }
    zs-box.item { outline: 2px dashed #d97706; }
    zs-box.field { outline: 2px solid #16a34a; background: rgba(22, 163, 74, 0.14); }
    zs-box.cand { outline: 2px solid #7c3aed; background: rgba(124, 58, 237, 0.18); }
    zs-tag { position: absolute; top: -18px; left: -2px; font: 600 11px/16px system-ui, sans-serif; padding: 0 5px;
             color: #fff; background: #16a34a; border-radius: 3px; white-space: nowrap; display: block; }
    zs-box.hover zs-tag { background: #2563eb; }
    zs-box.cand zs-tag { background: #7c3aed; }
    html.zs-picking, html.zs-picking * { cursor: crosshair !important; }
  `;
  const layer = document.createElement('zs-layer');
  document.documentElement.append(style, layer);
  document.documentElement.classList.add('zs-picking');

  const place = (box, el) => {
    const r = el.getBoundingClientRect();
    Object.assign(box.style, {
      top: `${r.top + scrollY}px`,
      left: `${r.left + scrollX}px`,
      width: `${r.width}px`,
      height: `${r.height}px`,
    });
  };

  const makeBox = (cls, el, label) => {
    const box = document.createElement('zs-box');
    box.className = cls;
    if (label) {
      const tag = document.createElement('zs-tag');
      tag.textContent = label;
      box.append(tag);
    }
    place(box, el);
    return box;
  };

  const hoverBox = document.createElement('zs-box');
  hoverBox.className = 'hover';
  const hoverTag = document.createElement('zs-tag');
  hoverBox.append(hoverTag);
  hoverBox.hidden = true;

  const fieldTargets = (field, listSelector, items) => {
    const roots = listSelector && field.scope !== 'page' ? items : [document];
    return roots.flatMap((root) => {
      // ":scope" = the list item itself
      const m = field.selector.trim() === ':scope' && root !== document ? [root] : qsa(root, field.selector);
      return field.multiple ? m : m.slice(0, 1);
    });
  };

  const redraw = () => {
    layer.replaceChildren(hoverBox);
    const boxes = [];
    const items = config.listSelector ? qsa(document, config.listSelector) : [];
    for (const it of items) boxes.push(makeBox('item', it));
    for (const f of config.fields) {
      for (const el of fieldTargets(f, config.listSelector, items)) boxes.push(makeBox('field', el, f.name));
    }
    const cand = config.candidate;
    if (cand) {
      const candItems = cand.listSelector ? qsa(document, cand.listSelector) : [];
      for (const el of fieldTargets(cand, cand.listSelector, candItems)) boxes.push(makeBox('cand', el, cand.name || 'new field'));
    }
    layer.append(...boxes.slice(0, MAX_BOXES));
  };

  // ---------- events ----------

  const isOurs = (el) => !el || el.closest('zs-layer');

  document.addEventListener('mouseover', (e) => {
    const el = e.target;
    if (isOurs(el) || !(el instanceof Element)) return;
    hoverTag.textContent = segment(el, false);
    place(hoverBox, el);
    hoverBox.hidden = false;
  }, true);

  document.addEventListener('mouseleave', () => { hoverBox.hidden = true; });

  // Nothing on the copied page should navigate or submit.
  for (const type of ['mousedown', 'mouseup', 'auxclick', 'dblclick', 'submit', 'contextmenu']) {
    document.addEventListener(type, (e) => { e.preventDefault(); e.stopPropagation(); }, true);
  }

  document.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const el = e.target;
    if (isOurs(el) || !(el instanceof Element)) return;
    lastPicked = el;
    send(describe(el));
  }, true);

  let lastPicked = null;

  window.addEventListener('message', (e) => {
    const msg = e.data;
    if (!msg || msg.source !== 'zenscrape-panel') return;
    if (msg.type === 'config') {
      config = { listSelector: msg.listSelector || null, fields: msg.fields || [], candidate: msg.candidate || null };
      redraw();
    }
    // e.g. the user clicked text inside a link but wants the link itself
    if (msg.type === 'select-parent') {
      const parent = lastPicked && lastPicked.parentElement;
      if (parent && parent !== document.body && parent !== document.documentElement) {
        lastPicked = parent;
        send(describe(parent));
      }
    }
  });

  window.addEventListener('resize', redraw);
  window.addEventListener('load', redraw);

  send({ type: 'ready', title: document.title });
})();
