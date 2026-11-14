/**
 * Lightweight in-flight request deduplicator, short-lived cache, and API auth header helper.
 * Prevents concurrent React components from flooding the backend with duplicate GET calls
 * and propagates X-API-Key when API_AUTH_KEY is configured.
 */

const inflightRequests = new Map();
const responseCache = new Map();

/**
 * Resolve optional X-API-Key header from runtime globals, Vite env, or localStorage.
 *
 * @param {Record<string, string>} [extraHeaders={}]
 * @returns {Record<string, string>}
 */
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
    // ignore storage access errors in restricted environments
  }
  if (apiKey && !headers['X-API-Key'] && !headers['Authorization']) {
    headers['X-API-Key'] = apiKey;
  }
  return headers;
}

/**
 * Deduplicated fetch wrapper for JSON GET requests.
 *
 * @param {string} url - Request URL
 * @param {RequestInit} [options] - Standard fetch options
 * @param {number} [ttlMs=15000] - In-memory cache TTL in milliseconds (default: 15s)
 * @returns {Promise<any>} Parsed JSON response
 */
export async function deduplicatedFetch(url, options = {}, ttlMs = 15000) {
  const method = (options.method || 'GET').toUpperCase();
  const mergedOptions = {
    ...options,
    headers: getAuthHeaders(options.headers || {}),
  };

  // Only deduplicate/cache idempotent GET requests
  if (method !== 'GET') {
    // Invalidate any cached GET response for this endpoint
    responseCache.delete(url);
    const res = await fetch(url, mergedOptions);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    }
    return res.json();
  }

  const now = Date.now();

  // 1. Check short-lived cache
  if (responseCache.has(url)) {
    const { timestamp, data } = responseCache.get(url);
    if (now - timestamp < ttlMs) {
      return data;
    }
    responseCache.delete(url);
  }

  // 2. Check existing in-flight request
  if (inflightRequests.has(url)) {
    return inflightRequests.get(url);
  }

  // 3. Initiate new fetch and register in-flight promise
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
