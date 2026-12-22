import React, { useState, useEffect, useMemo } from 'react';
import {
  Search,
  Plus,
  Edit2,
  Trash2,
  BookOpen,
  Eye,
  AlertTriangle,
  RefreshCw,
  X,
} from 'lucide-react';
import { useActiveHighlight } from '../context/ActiveHighlightContext';
import { apiFetch } from '../utils/apiDeduplicator';
import InspectionViewer from './InspectionViewer';

export default function ArchiveExplorer() {
  const { openIssueInReader } = useActiveHighlight();
  const [publications, setPublications] = useState([]);
  const [issues, setIssues] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [search, setSearch] = useState('');
  const [selectedPub, setSelectedPub] = useState('ALL');
  const [selectedStatus, setSelectedStatus] = useState('ALL');
  const [inspectingIssueId, setInspectingIssueId] = useState(null);
  const [editingIssue, setEditingIssue] = useState(null);
  const [showNewPub, setShowNewPub] = useState(false);
  const [newPubName, setNewPubName] = useState('');
  const [saving, setSaving] = useState(false);

  const loadArchive = async () => {
    setLoading(true);
    setError(null);
    try {
      const [npRes, issRes] = await Promise.all([
        apiFetch('/api/newspapers'),
        apiFetch('/api/issues?limit=100'),
      ]);
      if (!npRes.ok || !issRes.ok) throw new Error('Failed to load archive data');
      setPublications(await npRes.json());
      setIssues(await issRes.json());
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadArchive();
  }, []);

  const filteredIssues = useMemo(() => {
    const q = search.trim().toLowerCase();
    return issues.filter((iss) => {
      if (selectedPub !== 'ALL' && String(iss.newspaper_id) !== String(selectedPub)) return false;
      const st = (iss.ingestion_status || '').toLowerCase();
      if (selectedStatus === 'COMPLETED') {
        if (!(st === 'completed' || st === 'indexed' || st === 'parsed' || st === 'needs_review')) return false;
      } else if (selectedStatus === 'NEEDS_REVIEW') {
        if (!(Boolean(iss.needs_review) || st === 'needs_review')) return false;
      } else if (selectedStatus === 'FAILED') {
        if (st !== 'failed') return false;
      }
      if (!q) return true;
      return (
        (iss.newspaper_name || '').toLowerCase().includes(q) ||
        (iss.issue_date || '').toLowerCase().includes(q) ||
        (iss.edition || '').toLowerCase().includes(q)
      );
    });
  }, [issues, search, selectedPub, selectedStatus]);

  const handleDelete = async (id) => {
    if (!window.confirm(`Permanently delete issue #${id} and its indexed vectors/files?`)) return;
    try {
      const res = await apiFetch(`/api/issues/${id}`, { method: 'DELETE' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setIssues((prev) => prev.filter((i) => i.id !== id));
    } catch (err) {
      setError(`Delete failed: ${err.message}`);
    }
  };

  const handleSaveEdit = async (e) => {
    e.preventDefault();
    if (!editingIssue) return;
    setSaving(true);
    try {
      const res = await apiFetch(`/api/issues/${editingIssue.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          newspaper_id: Number(editingIssue.newspaper_id),
          issue_date: editingIssue.issue_date,
          edition: editingIssue.edition,
          needs_review: Boolean(editingIssue.needs_review),
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setEditingIssue(null);
      await loadArchive();
    } catch (err) {
      setError(`Update failed: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  const handleAddPub = async (e) => {
    e.preventDefault();
    if (!newPubName.trim()) return;
    setSaving(true);
    try {
      const res = await apiFetch('/api/newspapers', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: newPubName.trim() }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setNewPubName('');
      setShowNewPub(false);
      await loadArchive();
    } catch (err) {
      setError(`Could not add publication: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-6xl mx-auto p-4 sm:p-6 space-y-5">
        {/* Filters */}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative flex-1 min-w-[200px]">
            <Search className="w-4 h-4 text-ink-muted absolute left-3 top-2.5" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search paper, date, or edition…"
              className="w-full h-9 pl-9 pr-3 rounded-lg bg-surface border border-line text-sm text-ink placeholder:text-ink-muted focus:border-accent outline-none"
            />
          </div>

          <select
            value={selectedPub}
            onChange={(e) => setSelectedPub(e.target.value)}
            className="h-9 px-3 rounded-lg bg-surface border border-line text-sm text-ink outline-none"
          >
            <option value="ALL">All publications</option>
            {publications.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>

          <select
            value={selectedStatus}
            onChange={(e) => setSelectedStatus(e.target.value)}
            className="h-9 px-3 rounded-lg bg-surface border border-line text-sm text-ink outline-none"
          >
            <option value="ALL">All statuses</option>
            <option value="COMPLETED">Completed</option>
            <option value="NEEDS_REVIEW">Needs Review</option>
            <option value="FAILED">Failed</option>
          </select>

          <button
            type="button"
            onClick={loadArchive}
            className="h-9 px-3 rounded-lg bg-surface border border-line hover:bg-elevated text-sm text-ink-secondary flex items-center gap-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>

          <button
            type="button"
            onClick={() => setShowNewPub(true)}
            className="h-9 px-3 rounded-lg bg-accent text-white text-sm font-medium hover:opacity-90 flex items-center gap-1.5"
          >
            <Plus className="w-4 h-4" />
            Add paper
          </button>
        </div>

        {error && (
          <div className="panel p-3 border-danger/40 text-sm text-danger flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* Table */}
        <div className="panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm text-left">
              <thead className="bg-elevated text-xs text-ink-secondary border-b border-line">
                <tr>
                  <th className="px-4 py-3 font-medium">Publication</th>
                  <th className="px-4 py-3 font-medium">Date</th>
                  <th className="px-4 py-3 font-medium">Edition</th>
                  <th className="px-4 py-3 font-medium">Pages</th>
                  <th className="px-4 py-3 font-medium">Articles</th>
                  <th className="px-4 py-3 font-medium">Status</th>
                  <th className="px-4 py-3 font-medium text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {loading ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-10 text-center text-ink-muted">
                      Loading archive…
                    </td>
                  </tr>
                ) : filteredIssues.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-10 text-center text-ink-muted">
                      No matching editions found.
                    </td>
                  </tr>
                ) : (
                  filteredIssues.map((iss) => {
                    const needsReview =
                      Boolean(iss.needs_review) || (iss.ingestion_status || '').toLowerCase() === 'needs_review';
                    const failed = (iss.ingestion_status || '').toLowerCase() === 'failed';
                    return (
                      <tr key={iss.id} className="hover:bg-elevated/40 transition-colors">
                        <td className="px-4 py-3 font-serif font-semibold text-ink">{iss.newspaper_name}</td>
                        <td className="px-4 py-3 font-mono text-xs text-ink-secondary">{iss.issue_date}</td>
                        <td className="px-4 py-3 text-ink-secondary">{iss.edition || '—'}</td>
                        <td className="px-4 py-3 font-mono text-xs text-ink-secondary">{iss.total_pages || 0}</td>
                        <td className="px-4 py-3 font-mono text-xs text-ink-secondary">{iss.article_count || 0}</td>
                        <td className="px-4 py-3">
                          {needsReview ? (
                            <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-accent-editorial/15 text-accent-editorial">
                              Needs Review
                            </span>
                          ) : failed ? (
                            <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-danger/15 text-danger">
                              Failed
                            </span>
                          ) : (
                            <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-accent-teal/15 text-accent-teal capitalize">
                              {iss.ingestion_status || 'completed'}
                            </span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          <div className="flex items-center justify-end gap-1">
                            <button type="button" onClick={() => openIssueInReader(iss.id, 1)} className="p-1.5 rounded-lg hover:bg-accent-soft text-ink-secondary hover:text-accent" title="Open in Reader">
                              <BookOpen className="w-4 h-4" />
                            </button>
                            <button type="button" onClick={() => setInspectingIssueId(iss.id)} className="p-1.5 rounded-lg hover:bg-elevated text-ink-secondary hover:text-ink" title="Inspect chunks">
                              <Eye className="w-4 h-4" />
                            </button>
                            <button type="button" onClick={() => setEditingIssue({ ...iss })} className="p-1.5 rounded-lg hover:bg-elevated text-ink-secondary hover:text-ink" title="Edit metadata">
                              <Edit2 className="w-4 h-4" />
                            </button>
                            <button type="button" onClick={() => handleDelete(iss.id)} className="p-1.5 rounded-lg hover:bg-danger/10 text-ink-secondary hover:text-danger" title="Delete issue">
                              <Trash2 className="w-4 h-4" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* Add Publication Modal */}
      {showNewPub && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <form onSubmit={handleAddPub} className="panel p-5 w-full max-w-sm space-y-4 shadow-xl">
            <div className="flex items-center justify-between">
              <h3 className="font-serif text-lg font-bold">Add publication</h3>
              <button type="button" onClick={() => setShowNewPub(false)}><X className="w-4 h-4" /></button>
            </div>
            <input
              type="text"
              required
              value={newPubName}
              onChange={(e) => setNewPubName(e.target.value)}
              placeholder="e.g. The Hindu"
              className="w-full h-10 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none focus:border-accent"
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setShowNewPub(false)} className="px-3 py-2 rounded-lg text-sm text-ink-secondary hover:bg-elevated">Cancel</button>
              <button type="submit" disabled={saving} className="px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium">Save</button>
            </div>
          </form>
        </div>
      )}

      {/* Edit Issue Modal */}
      {editingIssue && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <form onSubmit={handleSaveEdit} className="panel p-5 w-full max-w-md space-y-4 shadow-xl">
            <div className="flex items-center justify-between">
              <h3 className="font-serif text-lg font-bold">Edit edition #{editingIssue.id}</h3>
              <button type="button" onClick={() => setEditingIssue(null)}><X className="w-4 h-4" /></button>
            </div>
            <label className="block space-y-1 text-xs font-medium text-ink-secondary">
              Publication
              <select
                value={editingIssue.newspaper_id || ''}
                onChange={(e) => setEditingIssue({ ...editingIssue, newspaper_id: e.target.value })}
                className="w-full h-9 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none"
              >
                {publications.map((p) => (
                  <option key={p.id} value={p.id}>{p.name}</option>
                ))}
              </select>
            </label>
            <label className="block space-y-1 text-xs font-medium text-ink-secondary">
              Date
              <input
                type="date"
                value={editingIssue.issue_date || ''}
                onChange={(e) => setEditingIssue({ ...editingIssue, issue_date: e.target.value })}
                className="w-full h-9 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none"
              />
            </label>
            <label className="block space-y-1 text-xs font-medium text-ink-secondary">
              Edition
              <input
                type="text"
                value={editingIssue.edition || ''}
                onChange={(e) => setEditingIssue({ ...editingIssue, edition: e.target.value })}
                className="w-full h-9 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none"
              />
            </label>
            <label className="flex items-center gap-2 text-sm text-ink">
              <input
                type="checkbox"
                checked={Boolean(editingIssue.needs_review)}
                onChange={(e) => setEditingIssue({ ...editingIssue, needs_review: e.target.checked })}
              />
              Needs Review
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setEditingIssue(null)} className="px-3 py-2 rounded-lg text-sm text-ink-secondary hover:bg-elevated">Cancel</button>
              <button type="submit" disabled={saving} className="px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium">Save changes</button>
            </div>
          </form>
        </div>
      )}

      {/* Inspection Modal */}
      {inspectingIssueId && (
        <div className="fixed inset-0 bg-black/45 flex items-center justify-center p-4 z-50">
          <div className="w-full max-w-4xl max-h-[88vh] overflow-y-auto">
            <InspectionViewer initialIssueId={inspectingIssueId} onClose={() => setInspectingIssueId(null)} />
          </div>
        </div>
      )}
    </div>
  );
}
