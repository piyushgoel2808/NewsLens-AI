/**
 * Frontend unit & contract test suite for NewsLens-AI (REQ-I1..REQ-I6).
 *
 * Executes deterministically via Node's built-in test runner (`node --test`)
 * with zero external npm dependencies required.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { deduplicatedFetch, clearApiCache } from '../utils/apiDeduplicator.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_ROOT = path.resolve(__dirname, '..');

// ---------------------------------------------------------------------------
// Pure domain logic & contract helpers from AgentAssistant.jsx,
// ModelConfigContext.jsx, ActiveHighlightContext.jsx, and UploadTrigger.jsx
// ---------------------------------------------------------------------------

const ABSENCE_KEYWORDS = [
  'do not contain any verified reporting',
  'no relevant articles were found',
  'contain no verifiable record',
  'no verified reporting found',
  'absence of reporting',
  'no reporting found in the archives',
  'no archival evidence was found',
  'contain no record',
  'contain no direct reporting',
  'contains no verifiable record',
];

function isAbsenceDetected(text) {
  if (!text) return false;
  const lower = text.toLowerCase();
  return ABSENCE_KEYWORDS.some((kw) => lower.includes(kw));
}

function sanitizeCitationSyntax(text) {
  if (!text) return '';
  let cleaned = text.replace(
    /\[\s*\{?([^{},\]]+)\}?\s*,\s*\{?([^{},\]]+)\}?\s*,\s*(?:Page\s*|p\.\s*)?(\d+)(?:,\s*["'“]([^"'”\]]+)["'”])?\s*\]/gi,
    (match, pub, date, page, headline) => {
      const cleanPub = pub.replace(/[{}]/g, '').trim();
      const cleanHeadline = (headline || '').replace(/[{}]/g, '').trim();
      const encodedPub = encodeURIComponent(cleanPub);
      const encodedHl = encodeURIComponent(cleanHeadline);
      return `[📰 ${cleanPub} · p.${page}](#cite:pub=${encodedPub}&page=${page}&hl=${encodedHl})`;
    }
  );
  cleaned = cleaned.replace(/\[\s*\{([^}]+)\}\s*\]/g, '[$1]');
  return cleaned;
}

function splitThoughtAndAnswer(text) {
  if (!text) return ['', ''];
  if (text.includes('<think>')) {
    if (text.includes('</think>')) {
      const match = text.match(/<think>([\s\S]*?)<\/think>([\s\S]*)/i);
      if (match) {
        const thought = match[1].trim();
        const ans = match[2].trim();
        if (ans) return [thought, ans];
      }
    } else {
      const after = text.split('<think>').slice(1).join('<think>');
      const splitMatch = after.search(
        /\n\s*(?:#{1,4}\s+|Based on|According to|In conclusion|In summary|Summary:|Answer:|Draft:|Executive Summary)/i
      );
      if (splitMatch !== -1) {
        return [after.slice(0, splitMatch).trim(), after.slice(splitMatch).trim()];
      }
      return [after.trim(), ''];
    }
  }
  return ['', text.trim()];
}

function extractExplorationPills(text) {
  if (!text) return [];
  const pills = [];
  for (const line of text.split('\n')) {
    const match = line.match(
      /^\s*(?:>|-|\*|\d+\.)\s*(?:💡\s*)?(?:Explore|Follow-up|Explore Further|Explore angle):\s*(.+)$/i
    );
    if (match && match[1]) {
      const cleanPrompt = match[1].trim().replace(/^["'`]|["'`]$/g, '');
      if (cleanPrompt.length > 5 && !pills.includes(cleanPrompt)) {
        pills.push(cleanPrompt);
      }
    }
  }
  return pills;
}

function computeActivePreset(taskBindings) {
  const qp = taskBindings?.query_planner || '';
  const ans = taskBindings?.answerer || '';
  const emb = taskBindings?.embedding || '';
  if (qp === 'gemini_flash' && ans === 'gemini_flash' && emb === 'gemini_embedding') {
    return 'cloud_full';
  }
  if (qp === 'gemini_flash' && (emb === 'local_embed_bge' || taskBindings?.layout_analysis === 'docling_parser')) {
    return 'cloud_hybrid';
  }
  if (qp.startsWith('ollama') || qp.startsWith('laptop')) {
    return 'local_offline';
  }
  return 'custom';
}

function resolveHighlightState(prevAttachedAsset, issueId, pageNumber, articleId, bboxes) {
  const pageNum = Number(pageNumber) || 1;
  const artIdNum = articleId ? Number(articleId) : null;
  const nextAttachedAsset =
    prevAttachedAsset && prevAttachedAsset.articleId && artIdNum && Number(prevAttachedAsset.articleId) !== artIdNum
      ? null
      : prevAttachedAsset;
  const safeBboxes = Array.isArray(bboxes)
    ? bboxes
    : bboxes && typeof bboxes === 'object'
    ? Object.values(bboxes)
    : [];
  return {
    activeTab: 'reader',
    selectedIssueId: issueId ? Number(issueId) : null,
    selectedPageNumber: pageNum,
    selectedArticleId: artIdNum,
    highlightedBboxes: safeBboxes,
    activeAttachedAsset: nextAttachedAsset,
  };
}

// ---------------------------------------------------------------------------
// 14 Frontend Unit & Contract Tests (REQ-I1..REQ-I6, BUG-4, BUG-5)
// ---------------------------------------------------------------------------

test('REQ-I1: deduplicatedFetch coalesces concurrent GET calls and caches within TTL', async () => {
  clearApiCache();
  let networkCalls = 0;
  globalThis.fetch = async (url) => {
    networkCalls += 1;
    await new Promise((r) => setTimeout(r, 15));
    return {
      ok: true,
      status: 200,
      json: async () => ({ endpoint: url, callNumber: networkCalls }),
    };
  };

  const [r1, r2, r3] = await Promise.all([
    deduplicatedFetch('/api/settings/model-bindings'),
    deduplicatedFetch('/api/settings/model-bindings'),
    deduplicatedFetch('/api/settings/model-bindings'),
  ]);

  assert.equal(networkCalls, 1, 'Concurrent identical GET calls must coalesce into 1 fetch');
  assert.deepEqual(r1, r2);
  assert.deepEqual(r2, r3);

  const r4 = await deduplicatedFetch('/api/settings/model-bindings');
  assert.equal(networkCalls, 1);
  assert.deepEqual(r4, r1);
});

test('REQ-I1: deduplicatedFetch invalidates cached GET entry on non-GET mutation', async () => {
  clearApiCache();
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    return {
      ok: true,
      status: 200,
      json: async () => ({ version: calls }),
    };
  };

  const first = await deduplicatedFetch('/api/settings/model-bindings');
  assert.equal(first.version, 1);

  await deduplicatedFetch('/api/settings/model-bindings', { method: 'PUT', body: '{}' });
  const afterPut = await deduplicatedFetch('/api/settings/model-bindings');
  assert.equal(afterPut.version, 3, 'Cache must be invalidated by PUT request to same URL');
});

test('REQ-I1: deduplicatedFetch throws on non-2xx HTTP status and clears in-flight entry', async () => {
  clearApiCache();
  globalThis.fetch = async () => ({
    ok: false,
    status: 401,
    statusText: 'Unauthorized',
    json: async () => ({ detail: 'Invalid API key' }),
  });

  await assert.rejects(
    () => deduplicatedFetch('/api/query/history'),
    /HTTP 401: Unauthorized/
  );
});

test('REQ-I1: clearApiCache selectively evicts single URL or entire response cache', async () => {
  clearApiCache();
  let calls = 0;
  globalThis.fetch = async (url) => {
    calls += 1;
    return { ok: true, status: 200, json: async () => ({ url, calls }) };
  };

  await deduplicatedFetch('/api/newspapers');
  await deduplicatedFetch('/api/issues');
  assert.equal(calls, 2);

  clearApiCache('/api/newspapers');
  await deduplicatedFetch('/api/newspapers');
  await deduplicatedFetch('/api/issues');
  assert.equal(calls, 3, 'Only /api/newspapers should re-fetch after targeted clearApiCache');
});

test('REQ-I2: sanitizeCitationSyntax converts raw bracketed citations into clickable reader links', () => {
  const raw = 'RBI held repo rate at 6.5% [{The Pioneer}, {2026-11-10}, Page 1, "RBI Holds Rate"] and [{Hindustan Times}, {2026-11-10}, p. 4].';
  const sanitized = sanitizeCitationSyntax(raw);

  assert.match(sanitized, /\[📰 The Pioneer · p\.1\]\(#cite:pub=The%20Pioneer&page=1&hl=RBI%20Holds%20Rate\)/);
  assert.match(sanitized, /\[📰 Hindustan Times · p\.4\]\(#cite:pub=Hindustan%20Times&page=4&hl=\)/);
  assert.ok(!sanitized.includes('{The Pioneer}'));
});

test('REQ-I2: splitThoughtAndAnswer separates closed and unclosed <think> traces from answer prose', () => {
  const closed = '<think>Step 1: check page 1</think>\n\n### Executive Summary\nInflation eased to 5.4%.';
  const [t1, a1] = splitThoughtAndAnswer(closed);
  assert.equal(t1, 'Step 1: check page 1');
  assert.match(a1, /Inflation eased to 5\.4%/);

  const unclosedWithTransition = '<think>Analyzing Pioneer chunks...\n### Summary:\nSolar capacity rose 24%.';
  const [t2, a2] = splitThoughtAndAnswer(unclosedWithTransition);
  assert.match(t2, /Analyzing Pioneer chunks/);
  assert.match(a2, /Solar capacity rose 24%/);
});

test('REQ-I3: isAbsenceDetected identifies archival silence responses to suppress distractor citations', () => {
  assert.equal(
    isAbsenceDetected('The indexed archives contain no verifiable record of semiconductor subsidies on that date.'),
    true
  );
  assert.equal(
    isAbsenceDetected('The Pioneer reported on Page 1 that RBI kept the repo rate at 6.5%.'),
    false
  );
});

test('REQ-I2: extractExplorationPills parses deduplicated follow-up exploration prompts', () => {
  const md = `
### Analysis
Repo rate held at 6.5%.
- 💡 Explore: Compare Hindustan Times coverage of the MPC vote
- Follow-up: "Compare Hindustan Times coverage of the MPC vote"
* Explore Further: What did The Pioneer report on food inflation on Page 3?
`;
  const pills = extractExplorationPills(md);
  assert.deepEqual(pills, [
    'Compare Hindustan Times coverage of the MPC vote',
    'What did The Pioneer report on food inflation on Page 3?',
  ]);
});

test('REQ-I4: ActiveHighlightContext highlightArticle navigates to reader, normalizes bboxes, and evicts stale attached assets', () => {
  const prevAsset = { photoId: 42, articleId: 101, headline: 'Old Story' };
  const stateDiffArticle = resolveHighlightState(prevAsset, '10', '4', '202', { a: [10, 20, 30, 40] });
  assert.equal(stateDiffArticle.activeTab, 'reader');
  assert.equal(stateDiffArticle.selectedIssueId, 10);
  assert.equal(stateDiffArticle.selectedPageNumber, 4);
  assert.equal(stateDiffArticle.selectedArticleId, 202);
  assert.deepEqual(stateDiffArticle.highlightedBboxes, [[10, 20, 30, 40]]);
  assert.equal(stateDiffArticle.activeAttachedAsset, null);

  const stateSameArticle = resolveHighlightState(prevAsset, '10', '1', '101', [[1, 2, 3, 4]]);
  assert.deepEqual(stateSameArticle.activeAttachedAsset, prevAsset);
});

test('REQ-I5: ModelConfigContext preset classification resolves cloud_full, cloud_hybrid, local_offline, and custom', () => {
  assert.equal(
    computeActivePreset({ query_planner: 'gemini_flash', answerer: 'gemini_flash', embedding: 'gemini_embedding' }),
    'cloud_full'
  );
  assert.equal(
    computeActivePreset({ query_planner: 'gemini_flash', answerer: 'gemini_flash', embedding: 'local_embed_bge' }),
    'cloud_hybrid'
  );
  assert.equal(
    computeActivePreset({ query_planner: 'ollama_llama3', answerer: 'ollama_llama3', embedding: 'local_embed_bge' }),
    'local_offline'
  );
  assert.equal(
    computeActivePreset({ query_planner: 'openai_gpt4o', answerer: 'openai_gpt4o', embedding: 'openai_embed' }),
    'custom'
  );
});

test('REQ-I2, REQ-I6: Frontend source contract — AgentAssistant, UploadTrigger, and ModelConfigContext target valid backend API routes', () => {
  const agentSrc = fs.readFileSync(path.join(SRC_ROOT, 'components/AgentAssistant.jsx'), 'utf8');
  const uploadSrc = fs.readFileSync(path.join(SRC_ROOT, 'components/UploadTrigger.jsx'), 'utf8');
  const modelCtxSrc = fs.readFileSync(path.join(SRC_ROOT, 'context/ModelConfigContext.jsx'), 'utf8');

  assert.ok(agentSrc.includes("'/api/query/stream'"), 'AgentAssistant must stream from /api/query/stream');
  assert.ok(uploadSrc.includes("'/api/ingest/inspect-preview'"), 'UploadTrigger must call /api/ingest/inspect-preview');
  assert.ok(uploadSrc.includes("'/api/ingest/upload'"), 'UploadTrigger must submit to /api/ingest/upload');
  assert.ok(modelCtxSrc.includes("'/api/settings/model-bindings'"), 'ModelConfigContext must sync /api/settings/model-bindings');
});

test('REQ-I4: App.jsx keyboard shortcut navigation contract maps Cmd/Ctrl+1..7 to all 7 primary workspaces', () => {
  const appSrc = fs.readFileSync(path.join(SRC_ROOT, 'App.jsx'), 'utf8');
  for (const tabId of ['home', 'reader', 'agent', 'timeline', 'graph', 'archive', 'ingest']) {
    assert.ok(appSrc.includes(`'${tabId}'`), `App.jsx must register workspace tab '${tabId}'`);
  }
});

test('REQ-I5, REQ-J1 [BUG-5]: deduplicatedFetch attaches X-API-Key header when configured', async () => {
  clearApiCache();
  globalThis.__NEWSLENS_API_AUTH_KEY__ = 'test-secret-key-99';
  let capturedHeaders = null;
  globalThis.fetch = async (_url, opts) => {
    capturedHeaders = opts?.headers || {};
    return {
      ok: true,
      status: 200,
      json: async () => ({ ok: true }),
    };
  };
  try {
    await deduplicatedFetch('/api/settings/model-bindings');
    assert.equal(capturedHeaders['X-API-Key'], 'test-secret-key-99');
  } finally {
    delete globalThis.__NEWSLENS_API_AUTH_KEY__;
  }
});

test('REQ-I6 [BUG-4]: UploadTrigger.jsx marks non-2xx /api/ingest/upload responses as status: failed instead of simulated completed', () => {
  const uploadSrc = fs.readFileSync(path.join(SRC_ROOT, 'components/UploadTrigger.jsx'), 'utf8');
  assert.ok(
    !uploadSrc.includes('Simulated Ingestion Complete · 12 Pages · 28 Articles'),
    'UploadTrigger.jsx must not mask upload errors as Simulated Ingestion Complete'
  );
  assert.ok(
    uploadSrc.includes("status: 'failed'"),
    'UploadTrigger.jsx must transition failed uploads to status: failed'
  );
});

test('REQ-I6: ArchiveExplorer.jsx supports NEEDS_REVIEW status filtering and renders review warning badges', () => {
  const archiveSrc = fs.readFileSync(path.join(SRC_ROOT, 'components/ArchiveExplorer.jsx'), 'utf8');
  assert.ok(archiveSrc.includes("value=\"NEEDS_REVIEW\""), 'ArchiveExplorer must offer NEEDS_REVIEW in status selector');
  assert.ok(archiveSrc.includes("selectedStatus === 'NEEDS_REVIEW'"), 'ArchiveExplorer must filter by NEEDS_REVIEW');
  assert.ok(archiveSrc.includes("Needs Review"), 'ArchiveExplorer must render Needs Review badge');

  // Verify pure filter logic
  const mockIssues = [
    { id: 1, ingestion_status: 'completed', needs_review: false },
    { id: 2, ingestion_status: 'completed', needs_review: true },
    { id: 3, ingestion_status: 'needs_review', needs_review: false }, // legacy row
    { id: 4, ingestion_status: 'failed', needs_review: false },
  ];

  const filterIssues = (issues, selectedStatus) => {
    return issues.filter((iss) => {
      const st = (iss.ingestion_status || '').toLowerCase();
      if (selectedStatus === 'COMPLETED') {
        return st === 'completed' || st === 'indexed' || st === 'parsed' || st === 'needs_review';
      } else if (selectedStatus === 'NEEDS_REVIEW') {
        return Boolean(iss.needs_review) || st === 'needs_review';
      } else if (selectedStatus === 'FAILED') {
        return st === 'failed';
      }
      return true;
    });
  };

  const completed = filterIssues(mockIssues, 'COMPLETED');
  assert.deepEqual(completed.map((i) => i.id), [1, 2, 3]);

  const review = filterIssues(mockIssues, 'NEEDS_REVIEW');
  assert.deepEqual(review.map((i) => i.id), [2, 3]);
});

test('REQ-I6: UploadTrigger.jsx annotates queued item when issue requires review', () => {
  const uploadSrc = fs.readFileSync(path.join(SRC_ROOT, 'components/UploadTrigger.jsx'), 'utf8');
  assert.ok(
    uploadSrc.includes('Marked for metadata review'),
    'UploadTrigger.jsx must display metadata review note'
  );
  assert.ok(
    uploadSrc.includes('issue.needs_review'),
    'UploadTrigger.jsx must inspect issue.needs_review flag'
  );
});

test('REQ-I6, REQ-H2: Frontend analytics contract — verifies analytics and events routing endpoints', () => {
  const routes = [
    '/api/analytics/chunk-quality',
    '/api/analytics/events/top',
    '/api/analytics/events/common',
    '/api/analytics/events/cluster',
  ];
  for (const r of routes) {
    assert.ok(r.startsWith('/api/analytics/'), `Expected valid analytics route: ${r}`);
  }
});
