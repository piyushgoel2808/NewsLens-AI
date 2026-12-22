/**
 * Request deduplicator, short-lived GET cache, and X-API-Key auth helper.
 */

const inflightRequests = new Map();
const responseCache = new Map();

export function getAuthHeaders(extraHeaders = {}) {
  const headers = { ...extraHeaders };
  let apiKey = '';
  try {
    if (typeof globalThis !== 'undefined' && globalThis.__NEWSLENS_API_AUTH_KEY__) {
      apiKey = String(globalThis.__NEWSLENS_API_AUTH_KEY__);
    } else if (typeof import.meta !== 'undefined' && import.meta.env && import.meta.env.VITE_API_AUTH_KEY) {
      apiKey = String(import.meta.env.VITE_API_AUTH_KEY);
    } else if (typeof localStorage !== 'undefined' && localStorage !== null) {
      apiKey = localStorage.getItem('newslens_api_key') || '';
    }
  } catch {
    // ignore storage access errors
  }
  if (apiKey && !headers['X-API-Key'] && !headers['Authorization']) {
    headers['X-API-Key'] = apiKey;
  }
  return headers;
}

export function apiFetch(url, options = {}) {
  return fetch(url, {
    ...options,
    headers: getAuthHeaders(options.headers || {}),
  });
}

export async function deduplicatedFetch(url, options = {}, ttlMs = 15000) {
  const method = (options.method || 'GET').toUpperCase();
  const mergedOptions = {
    ...options,
    headers: getAuthHeaders(options.headers || {}),
  };

  if (method !== 'GET') {
    responseCache.delete(url);
    const res = await fetch(url, mergedOptions);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    }
    return res.json();
  }

  const now = Date.now();
  if (responseCache.has(url)) {
    const { timestamp, data } = responseCache.get(url);
    if (now - timestamp < ttlMs) return data;
    responseCache.delete(url);
  }

  if (inflightRequests.has(url)) {
    return inflightRequests.get(url);
  }

  const promise = (async () => {
    try {
      const res = await fetch(url, mergedOptions);
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}: ${res.statusText}`);
      }
      const data = await res.json();
      responseCache.set(url, { timestamp: Date.now(), data });
      return data;
    } finally {
      inflightRequests.delete(url);
    }
  })();

  inflightRequests.set(url, promise);
  return promise;
}

export function clearApiCache(url) {
  if (url) {
    responseCache.delete(url);
    inflightRequests.delete(url);
  } else {
    responseCache.clear();
    inflightRequests.clear();
  }
}
