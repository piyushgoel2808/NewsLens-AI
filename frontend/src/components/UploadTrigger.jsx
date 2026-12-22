import React, { useState, useEffect, useRef } from 'react';
import {
  Upload,
  FileText,
  CheckCircle2,
  AlertTriangle,
  Loader2,
  Trash2,
  BookOpen,
  Eye,
  X,
} from 'lucide-react';
import { apiFetch } from '../utils/apiDeduplicator';
import { useActiveHighlight } from '../context/ActiveHighlightContext';
import InspectionViewer from './InspectionViewer';

export default function UploadTrigger() {
  const { openIssueInReader } = useActiveHighlight();
  const [newspapers, setNewspapers] = useState([]);
  const [selectedPub, setSelectedPub] = useState('');
  const [issueDate, setIssueDate] = useState('');
  const [edition, setEdition] = useState('');
  const [files, setFiles] = useState([]);
  const [dragging, setDragging] = useState(false);
  const [queue, setQueue] = useState([]);
  const [inspectingId, setInspectingId] = useState(null);
  const inputRef = useRef(null);

  useEffect(() => {
    apiFetch('/api/newspapers')
      .then((r) => (r.ok ? r.json() : []))
      .then((data) => setNewspapers(Array.isArray(data) ? data : []))
      .catch(() => setNewspapers([]));
  }, []);

  const addFiles = async (fileList) => {
    const incoming = Array.from(fileList || []).filter(
      (f) => f.name.toLowerCase().endsWith('.pdf') || f.name.toLowerCase().endsWith('.zip')
    );
    if (!incoming.length) return;
    setFiles((prev) => [...prev, ...incoming]);

    // Auto-preview metadata for the first PDF
    if (!selectedPub && !issueDate && incoming[0].name.toLowerCase().endsWith('.pdf')) {
      try {
        const fd = new FormData();
        fd.append('file', incoming[0]);
        const res = await apiFetch('/api/ingest/inspect-preview', { method: 'POST', body: fd });
        if (res.ok) {
          const preview = await res.json();
          if (preview.detected_newspaper) setSelectedPub(preview.detected_newspaper);
          if (preview.detected_date) setIssueDate(preview.detected_date);
          if (preview.detected_edition) setEdition(preview.detected_edition);
        }
      } catch {
        // user can fill manually
      }
    }
  };

  const pollIssue = (jobKey, issueId) => {
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/issues/${issueId}`);
        if (!res.ok) return;
        const issue = await res.json();
        const st = (issue.ingestion_status || '').toLowerCase();
        const needsReview = Boolean(issue.needs_review) || st === 'needs_review';
        if (st === 'completed' || st === 'indexed' || st === 'needs_review') {
          clearInterval(timer);
          setQueue((prev) =>
            prev.map((q) =>
              q.key === jobKey
                ? {
                    ...q,
                    status: 'completed',
                    issueId,
                    needsReview,
                    note: needsReview
                      ? 'Marked for metadata review — check paper name or date in Archive.'
                      : `${issue.total_pages || 0} pages · ${issue.article_count || 0} articles indexed.`,
                  }
                : q
            )
          );
        } else if (st === 'failed') {
          clearInterval(timer);
          setQueue((prev) =>
            prev.map((q) =>
              q.key === jobKey
                ? { ...q, status: 'failed', issueId, note: issue.error_message || 'Ingestion failed.' }
                : q
            )
          );
        } else {
          setQueue((prev) =>
            prev.map((q) => (q.key === jobKey ? { ...q, note: `Status: ${st || 'processing'}…` } : q))
          );
        }
      } catch {
        // keep polling briefly
      }
    }, 3000);
  };

  const handleUpload = async (e) => {
    e.preventDefault();
    if (!files.length) return;

    const batch = files.map((file, idx) => ({
      key: `${Date.now()}-${idx}-${file.name}`,
      name: file.name,
      file,
      status: 'uploading',
      issueId: null,
      needsReview: false,
      note: 'Uploading…',
    }));

    setQueue((prev) => [...batch, ...prev]);
    setFiles([]);

    for (const item of batch) {
      try {
        const fd = new FormData();
        fd.append('file', item.file);
        if (selectedPub) fd.append('newspaper_name', selectedPub);
        if (issueDate) fd.append('issue_date', issueDate);
        if (edition) fd.append('edition', edition);

        const response = await apiFetch('/api/ingest/upload', { method: 'POST', body: fd });
        if (!response.ok) {
          const errBody = await response.json().catch(() => ({}));
          throw new Error(errBody.detail || `HTTP ${response.status}`);
        }
        const data = await response.json();
        const issueId = data.issue_id || data.id;
        setQueue((prev) =>
          prev.map((q) =>
            q.key === item.key
              ? { ...q, status: 'processing', issueId, note: 'Processing pages…' }
              : q
          )
        );
        if (issueId) pollIssue(item.key, issueId);
      } catch (err) {
        setQueue((prev) =>
          prev.map((q) =>
            q.key === item.key
              ? { ...q, status: 'failed', note: err.message || 'Upload failed.' }
              : q
          )
        );
      }
    }
  };

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-3xl mx-auto p-4 sm:p-6 space-y-6">
        <form onSubmit={handleUpload} className="space-y-4">
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              addFiles(e.dataTransfer.files);
            }}
            onClick={() => inputRef.current?.click()}
            className={`panel p-8 sm:p-10 text-center border-2 border-dashed cursor-pointer transition-colors ${
              dragging ? 'border-accent bg-accent-soft/60' : 'border-line hover:border-accent/60'
            }`}
          >
            <input
              ref={inputRef}
              type="file"
              accept=".pdf,.zip"
              multiple
              onChange={(e) => addFiles(e.target.files)}
              className="hidden"
            />
            <Upload className="w-8 h-8 text-accent mx-auto mb-3" />
            <p className="text-sm font-medium text-ink">Drop newspaper PDF or ZIP files here</p>
            <p className="text-xs text-ink-muted mt-1">Or click to browse from your computer</p>
          </div>

          {files.length > 0 && (
            <div className="panel p-3 space-y-1.5">
              {files.map((f, i) => (
                <div key={`${f.name}-${i}`} className="flex items-center justify-between text-xs px-2 py-1">
                  <span className="flex items-center gap-2 text-ink truncate">
                    <FileText className="w-3.5 h-3.5 text-accent shrink-0" />
                    <span className="truncate">{f.name}</span>
                    <span className="text-ink-muted font-mono">({(f.size / (1024 * 1024)).toFixed(1)} MB)</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => setFiles((prev) => prev.filter((_, idx) => idx !== i))}
                    className="text-ink-muted hover:text-danger"
                    aria-label="Remove file"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="panel p-4 grid grid-cols-1 sm:grid-cols-3 gap-3">
            <label className="block space-y-1 text-xs font-medium text-ink-secondary">
              Publication (auto-detected if blank)
              <input
                list="newslens-pubs"
                value={selectedPub}
                onChange={(e) => setSelectedPub(e.target.value)}
                placeholder="e.g. The Pioneer"
                className="w-full h-9 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none focus:border-accent"
              />
              <datalist id="newslens-pubs">
                {newspapers.map((p) => (
                  <option key={p.id} value={p.name} />
                ))}
              </datalist>
            </label>
            <label className="block space-y-1 text-xs font-medium text-ink-secondary">
              Issue date
              <input
                type="date"
                value={issueDate}
                onChange={(e) => setIssueDate(e.target.value)}
                className="w-full h-9 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none focus:border-accent"
              />
            </label>
            <label className="block space-y-1 text-xs font-medium text-ink-secondary">
              Edition (optional)
              <input
                type="text"
                value={edition}
                onChange={(e) => setEdition(e.target.value)}
                placeholder="Delhi Morning"
                className="w-full h-9 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none focus:border-accent"
              />
            </label>
          </div>

          <button
            type="submit"
            disabled={!files.length}
            className="w-full h-10 rounded-xl bg-accent text-white text-sm font-medium hover:opacity-90 disabled:opacity-40 transition-opacity"
          >
            Start upload{files.length > 0 ? ` (${files.length})` : ''}
          </button>
        </form>

        {queue.length > 0 && (
          <section className="space-y-2.5">
            <h3 className="font-serif text-lg font-bold text-ink">Upload queue</h3>
            {queue.map((item) => (
              <div key={item.key} className="panel p-3.5 flex items-center justify-between gap-3">
                <div className="flex items-start gap-2.5 min-w-0">
                  {item.status === 'completed' ? (
                    <CheckCircle2 className={`w-4 h-4 mt-0.5 shrink-0 ${item.needsReview ? 'text-accent-editorial' : 'text-accent-teal'}`} />
                  ) : item.status === 'failed' ? (
                    <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-danger" />
                  ) : (
                    <Loader2 className="w-4 h-4 mt-0.5 shrink-0 animate-spin text-accent" />
                  )}
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-ink truncate">{item.name}</p>
                    <p className={`text-xs ${item.status === 'failed' ? 'text-danger' : 'text-ink-secondary'}`}>
                      {item.note}
                    </p>
                  </div>
                </div>

                {item.issueId && (
                  <div className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      onClick={() => openIssueInReader(item.issueId, 1)}
                      className="p-1.5 rounded-lg hover:bg-accent-soft text-ink-secondary hover:text-accent"
                      title="Open in Reader"
                    >
                      <BookOpen className="w-4 h-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => setInspectingId(item.issueId)}
                      className="p-1.5 rounded-lg hover:bg-elevated text-ink-secondary hover:text-ink"
                      title="Inspect chunks"
                    >
                      <Eye className="w-4 h-4" />
                    </button>
                  </div>
                )}
              </div>
            ))}
          </section>
        )}
      </div>

      {inspectingId && (
        <div className="fixed inset-0 bg-black/45 flex items-center justify-center p-4 z-50">
          <div className="w-full max-w-4xl max-h-[88vh] overflow-y-auto relative">
            <InspectionViewer initialIssueId={inspectingId} onClose={() => setInspectingId(null)} />
          </div>
        </div>
      )}
    </div>
  );
}
