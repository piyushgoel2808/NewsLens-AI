import React, { useState, useEffect } from 'react';
import { RefreshCw, Trash2, X, AlertTriangle } from 'lucide-react';
import { apiFetch } from '../utils/apiDeduplicator';

export default function InspectionViewer({ initialIssueId = '', onClose = null }) {
  const [issues, setIssues] = useState([]);
  const [selectedId, setSelectedId] = useState(String(initialIssueId || ''));
  const [data, setData] = useState(null);
  const [tab, setTab] = useState('chunks');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    apiFetch('/api/issues')
      .then((r) => (r.ok ? r.json() : []))
      .then((list) => {
        const arr = Array.isArray(list) ? list : [];
        setIssues(arr);
        if (!selectedId && arr.length > 0) setSelectedId(String(arr[0].id));
      })
      .catch(() => {});
  }, []);

  const fetchData = async (id) => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch(`/api/issues/${id}/inspection?chunk_limit=50&chunk_offset=0`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setData(await res.json());
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (selectedId) fetchData(selectedId);
  }, [selectedId]);

  const handleDelete = async () => {
    if (!selectedId || !window.confirm(`Permanently delete issue #${selectedId}?`)) return;
    const res = await apiFetch(`/api/issues/${selectedId}`, { method: 'DELETE' });
    if (res.ok) {
      setData(null);
      setSelectedId('');
    }
  };

  const items = tab === 'chunks' ? data?.chunks || [] : tab === 'pages' ? data?.pages || [] : data?.articles || [];

  return (
    <div className="panel p-5 space-y-4 shadow-xl">
      <div className="flex items-center justify-between border-b border-line pb-3">
        <h3 className="font-serif text-lg font-bold text-ink">Issue Inspector</h3>
        {onClose && (
          <button type="button" onClick={onClose} className="p-1 rounded-lg hover:bg-elevated text-ink-muted">
            <X className="w-4 h-4" />
          </button>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        <select
          value={selectedId}
          onChange={(e) => setSelectedId(e.target.value)}
          className="flex-1 min-w-[200px] h-9 px-3 rounded-lg bg-elevated border border-line text-xs text-ink font-mono"
        >
          <option value="">Select issue…</option>
          {issues.map((i) => (
            <option key={i.id} value={i.id}>
              #{i.id} · {i.newspaper_name} ({i.issue_date})
            </option>
          ))}
        </select>
        <button type="button" onClick={() => fetchData(selectedId)} className="h-9 px-3 rounded-lg border border-line hover:bg-elevated text-xs flex items-center gap-1">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh
        </button>
        <button type="button" onClick={handleDelete} disabled={!selectedId} className="h-9 px-3 rounded-lg bg-danger/10 text-danger text-xs flex items-center gap-1 disabled:opacity-40">
          <Trash2 className="w-3.5 h-3.5" />
          Delete
        </button>
      </div>

      {error && (
        <div className="text-xs text-danger flex items-center gap-1.5">
          <AlertTriangle className="w-3.5 h-3.5" /> {error}
        </div>
      )}

      <div className="flex gap-1 border-b border-line pb-2">
        {['chunks', 'articles', 'pages'].map((t) => (
          <button
            key={t}
            type="button"
            onClick={() => setTab(t)}
            className={`px-3 py-1 rounded-md text-xs font-medium capitalize ${
              tab === t ? 'bg-accent-soft text-accent' : 'text-ink-secondary hover:bg-elevated'
            }`}
          >
            {t} ({tab === t ? items.length : (data?.[t] || []).length})
          </button>
        ))}
      </div>

      <div className="max-h-96 overflow-y-auto space-y-2">
        {items.length === 0 ? (
          <p className="text-xs text-ink-muted py-6 text-center">No {tab} loaded.</p>
        ) : (
          items.map((it, idx) => (
            <div key={it.id || idx} className="p-3 rounded-lg bg-elevated text-xs space-y-1">
              <p className="font-semibold text-ink">
                {tab === 'chunks'
                  ? `Chunk #${it.id} · Article ${it.article_id}`
                  : tab === 'pages'
                  ? `Page ${it.page_number} · ${it.ingestion_status || ''}`
                  : it.headline || `Article #${it.id}`}
              </p>
              <p className="text-ink-secondary line-clamp-3 font-mono text-[11px]">
                {tab === 'chunks'
                  ? it.text
                  : tab === 'pages'
                  ? `OCR: ${it.ocr_engine || '—'} · Printed folio: ${it.printed_page_number || '—'}`
                  : `${it.section || '—'} · ${it.word_count || 0} words`}
              </p>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
