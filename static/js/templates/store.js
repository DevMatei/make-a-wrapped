import { normaliseTemplate } from './engine.js';
import { readLocal, writeLocal, removeLocal } from '../storage.js';

const SELECTED_KEY = 'wrappedTemplateSlug2026';
const DEFAULT_SLUG = 'holo-2026';
const LOCAL_KEY = 'wrappedLocalTemplate';
// real slugs can't contain a colon, so this never clashes with a library template
export const LOCAL_TEMPLATE_SLUG = 'yours:local';

let templateListCache = null;
let templateCache = Object.create(null);

async function request(path, options = {}) {
  const response = await fetch(path, { cache: 'no-store', ...options });
  if (!response.ok) {
    throw new Error(`Request failed (${response.status})`);
  }
  return response.json();
}

export async function fetchTemplateList() {
  if (templateListCache) {
    return templateListCache;
  }
  const payload = await request('/api/templates');
  if (!payload || !Array.isArray(payload.templates)) {
    throw new Error('Template list response was malformed');
  }
  templateListCache = payload.templates;
  return templateListCache;
}

export function readLocalTemplate() {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(LOCAL_KEY) || 'null');
    return parsed && Array.isArray(parsed.elements) ? parsed : null;
  } catch (error) {
    return null;
  }
}

// templates edited in the editor and kept in this browser only, they never go to the server
export function saveLocalTemplate(payload) {
  const record = { ...payload, slug: LOCAL_TEMPLATE_SLUG, origin: 'local' };
  try {
    window.localStorage.setItem(LOCAL_KEY, JSON.stringify(record));
    return { saved: true, droppedBackground: false };
  } catch (error) {
    if (!record.background || record.background.type !== 'image') {
      return { saved: false, droppedBackground: false };
    }
  }
  try {
    window.localStorage.setItem(LOCAL_KEY, JSON.stringify({ ...record, background: { type: 'solid', color: '#000000' } }));
    return { saved: true, droppedBackground: true };
  } catch (error) {
    return { saved: false, droppedBackground: false };
  }
}

export function removeLocalTemplate() {
  try {
    window.localStorage.removeItem(LOCAL_KEY);
  } catch (error) {}
}

export async function fetchTemplate(slug) {
  if (slug === LOCAL_TEMPLATE_SLUG) {
    const local = readLocalTemplate();
    if (!local) {
      throw new Error('No local template saved');
    }
    return normaliseTemplate(local);
  }
  const cached = templateCache[slug];
  if (cached) {
    return cached;
  }
  const payload = await request(`/api/templates/${encodeURIComponent(slug)}`);
  const template = normaliseTemplate(payload.template);
  templateCache[slug] = template;
  return template;
}

export function getSelectedSlug() {
  return readLocal(SELECTED_KEY) || DEFAULT_SLUG;
}

export function setSelectedSlug(slug) {
  if (slug) {
    writeLocal(SELECTED_KEY, slug);
  }
}

export function clearSelectedSlug() {
  removeLocal(SELECTED_KEY);
}

export function getTemplateListCache() {
  return templateListCache || [];
}

export function slugFromLocation() {
  const params = new URLSearchParams(window.location.search);
  return params.get('template') || '';
}

export async function loadSelectedTemplate() {
  const explicit = slugFromLocation();
  const slug = explicit || getSelectedSlug();
  try {
    const template = await fetchTemplate(slug);
    setSelectedSlug(template.slug);
    return { template, slug: template.slug, fromLocation: Boolean(explicit) };
  } catch (error) {
    console.warn('Selected template unavailable, falling back to default', error);
    const fallback = await fetchTemplate(DEFAULT_SLUG);
    setSelectedSlug(DEFAULT_SLUG);
    return { template: fallback, slug: DEFAULT_SLUG, fromLocation: false };
  }
}
