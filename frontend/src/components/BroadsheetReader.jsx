import React, { useState, useEffect, useMemo } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  ZoomIn,
  ZoomOut,
  RotateCcw,
  RefreshCw,
  Upload,
  AlertTriangle,
  Sparkles,
  MessageSquareText,
  Table,
  FileText,
  Loader2,
} from 'lucide-react';
import CanvasOverlay from './CanvasOverlay';
import { useActiveHighlight } from '../context/ActiveHighlightContext';
import { apiFetch } from '../utils/apiDeduplicator';

export default function BroadsheetReader() {
  const {
    selectedIssueId,
    setSelectedIssueId,
    selectedPageNumber,
    setSelectedPageNumber,
    selectedArticleId,
    setSelectedArticleId,
    highlightedBboxes,
    isPulsing,
    hoveredArticleId,
    setHoveredArticleId,
    attachAssetForAgent,
    setActiveTab,
    selectedModel,
  } = useActiveHighlight();

  const [issues, setIssues] = useState([]);
  const [inspection, setInspection] = useState(null);
  const [articleDetail, setArticleDetail] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [zoom, setZoom] = useState(1);
  const [layers, setLayers] = useState({ editorial: true, photos: true, tables: true, ads: false });
  const [analyzingPhotoId, setAnalyzingPhotoId] = useState(null);
  const [reingesting, setReingesting] = useState(false);

  useEffect(() => {
    apiFetch('/api/issues?limit=100')
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((data) => {
        const list = Array.isArray(data) ? data : [];
        setIssues(list);
        if (list.length > 0 && !selectedIssueId) setSelectedIssueId(list[0].id);
      })
      .catch((err) => setError(err.message));
  }, []);

  const loadInspection = async (issueId) => {
    if (!issueId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch(`/api/issues/${issueId}/inspection?chunk_limit=100`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setInspection(await res.json());
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (selectedIssueId) loadInspection(selectedIssueId);
  }, [selectedIssueId]);

  useEffect(() => {
    if (!selectedArticleId) {
      setArticleDetail(null);
      return;
    }
    apiFetch(`/api/articles/${selectedArticleId}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => setArticleDetail(data))
      .catch(() => setArticleDetail(null));
  }, [selectedArticleId]);

  const pages = inspection?.pages || [];
  const allArticles = inspection?.articles || [];
  const currentPage = useMemo(
    () => pages.find((p) => Number(p.page_number) === Number(selectedPageNumber)) || pages[0] || null,
    [pages, selectedPageNumber]
  );

  const pageArticles = useMemo(() => {
    if (!currentPage) return [];
    return allArticles.filter((a) => {
      const pList = Array.isArray(a.pages) ? a.pages : a.page_number ? [a.page_number] : [];
      return pList.map(Number).includes(Number(currentPage.page_number));
    });
  }, [allArticles, currentPage]);

  const handleAnalyzePhoto = async (photoId) => {
    setAnalyzingPhotoId(photoId);
    try {
      const model = selectedModel || 'gemini_flash';
      const res = await apiFetch(`/api/photos/${photoId}/analyze?model=${encodeURIComponent(model)}`, {
        method: 'POST',
      });
      if (res.ok && selectedArticleId) {
        const ref = await apiFetch(`/api/articles/${selectedArticleId}`);
        if (ref.ok) setArticleDetail(await ref.json());
      }
    } finally {
      setAnalyzingPhotoId(null);
    }
  };

  const handleReingestPage = async () => {
    if (!selectedIssueId || !currentPage) return;
    setReingesting(true);
    try {
      const res = await apiFetch(
        `/api/issues/${selectedIssueId}/pages/${currentPage.page_number}/reingest`,
        { method: 'POST' }
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await loadInspection(selectedIssueId);
    } catch (err) {
      setError(`Page re-ingestion failed: ${err.message}`);
    } finally {
      setReingesting(false);
    }
  };

  if (issues.length === 0 && !loading && !error) {
    return (
      <div className="h-full flex items-center justify-center p-6">
        <div className="panel p-8 max-w-md text-center space-y-3">
          <h2 className="font-serif text-xl font-bold text-ink">No editions to read yet</h2>
          <p className="text-sm text-ink-secondary">
            Upload a newspaper PDF to browse page scans and linked article overlays.
          </p>
          <button
            type="button"
            onClick={() => setActiveTab('ingest')}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium hover:opacity-90"
          >
            <Upload className="w-4 h-4" />
            Upload PDF
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="h-full flex flex-col min-h-0">
      {/* Toolbar */}
      <div className="px-3 sm:px-4 py-2 bg-surface border-b border-line flex flex-wrap items-center gap-2 shrink-0">
        <select
          value={selectedIssueId || ''}
          onChange={(e) => {
            setSelectedIssueId(Number(e.target.value));
            setSelectedPageNumber(1);
            setSelectedArticleId(null);
          }}
          className="h-8 px-2.5 rounded-lg bg-elevated border border-line text-xs text-ink max-w-[260px] outline-none"
        >
          {issues.map((iss) => (
            <option key={iss.id} value={iss.id}>
              {iss.newspaper_name} ({iss.issue_date})
            </option>
          ))}
        </select>

        <div className="flex items-center gap-1">
          <button
            type="button"
            disabled={!currentPage || currentPage.page_number <= 1}
            onClick={() => setSelectedPageNumber(Math.max(1, Number(selectedPageNumber) - 1))}
            className="h-8 w-8 rounded-lg border border-line hover:bg-elevated flex items-center justify-center disabled:opacity-35"
            aria-label="Previous page"
          >
            <ChevronLeft className="w-4 h-4" />
          </button>
          <span className="text-xs font-mono text-ink-secondary px-1.5">
            p.{currentPage?.page_number || selectedPageNumber} / {pages.length || '?'}
          </span>
          <button
            type="button"
            disabled={!currentPage || currentPage.page_number >= pages.length}
            onClick={() => setSelectedPageNumber(Math.min(pages.length, Number(selectedPageNumber) + 1))}
            className="h-8 w-8 rounded-lg border border-line hover:bg-elevated flex items-center justify-center disabled:opacity-35"
            aria-label="Next page"
          >
            <ChevronRight className="w-4 h-4" />
          </button>
        </div>

        <div className="flex items-center gap-1 ml-1">
          {['editorial', 'photos', 'tables', 'ads'].map((k) => (
            <button
              key={k}
              type="button"
              onClick={() => setLayers((prev) => ({ ...prev, [k]: !prev[k] }))}
              className={`h-7 px-2 rounded-md text-[11px] font-medium capitalize border transition-colors ${
                layers[k]
                  ? 'bg-accent-soft border-accent/40 text-accent'
                  : 'border-line text-ink-muted hover:bg-elevated'
              }`}
            >
              {k}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-1 ml-auto">
          <button type="button" onClick={() => setZoom((z) => Math.max(0.5, z - 0.2))} className="h-8 w-8 rounded-lg border border-line hover:bg-elevated flex items-center justify-center" aria-label="Zoom out">
            <ZoomOut className="w-3.5 h-3.5" />
          </button>
          <span className="text-xs font-mono w-11 text-center text-ink-secondary">{Math.round(zoom * 100)}%</span>
          <button type="button" onClick={() => setZoom((z) => Math.min(2.5, z + 0.2))} className="h-8 w-8 rounded-lg border border-line hover:bg-elevated flex items-center justify-center" aria-label="Zoom in">
            <ZoomIn className="w-3.5 h-3.5" />
          </button>
          <button type="button" onClick={() => setZoom(1)} className="h-8 w-8 rounded-lg border border-line hover:bg-elevated flex items-center justify-center" aria-label="Reset zoom">
            <RotateCcw className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            disabled={reingesting || !currentPage}
            onClick={handleReingestPage}
            className="h-8 px-2.5 rounded-lg border border-line hover:bg-elevated text-xs font-medium text-ink-secondary flex items-center gap-1 disabled:opacity-40"
            title="Re-run extraction for this page"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${reingesting ? 'animate-spin' : ''}`} />
            <span className="hidden sm:inline">Re-ingest</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="px-4 py-2 bg-danger/10 text-danger text-xs flex items-center gap-2 border-b border-danger/20">
          <AlertTriangle className="w-3.5 h-3.5" />
          <span>{error}</span>
        </div>
      )}

      {/* Split Pane */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
        {/* Left: Broadsheet Scan + SVG Overlay */}
        <div className="flex-1 min-h-0 overflow-auto bg-elevated/60 p-4 flex justify-center items-start">
          {loading && !currentPage ? (
            <div className="flex items-center gap-2 text-sm text-ink-muted py-20">
              <Loader2 className="w-4 h-4 animate-spin" />
              Loading edition…
            </div>
          ) : currentPage ? (
            <div
              className="relative bg-white shadow-lg border border-line transition-transform origin-top"
              style={{ width: `${Math.round(680 * zoom)}px` }}
            >
              <img
                src={currentPage.image_url || `/api/pages/${currentPage.id}/image`}
                alt={`Page ${currentPage.page_number}`}
                className="w-full h-auto block select-none"
              />
              <CanvasOverlay
                pageWidth={Number(currentPage.width_px) || 2800}
                pageHeight={Number(currentPage.height_px) || 4399}
                articles={pageArticles}
                selectedArticleId={selectedArticleId}
                hoveredArticleId={hoveredArticleId}
                pulsingArticleId={isPulsing ? selectedArticleId : null}
                customHighlightBboxes={highlightedBboxes}
                layers={layers}
                onSelectArticle={(id) => setSelectedArticleId(id)}
                onHoverArticle={setHoveredArticleId}
              />
            </div>
          ) : (
            <p className="text-sm text-ink-muted py-20">No page image available for this edition.</p>
          )}
        </div>

        {/* Right: Articles / Detail Pane */}
        <aside className="w-full lg:w-[390px] xl:w-[430px] border-t lg:border-t-0 lg:border-l border-line bg-surface flex flex-col min-h-0 max-h-[45vh] lg:max-h-none shrink-0">
          {articleDetail ? (
            <div className="flex-1 overflow-y-auto p-4 space-y-4">
              <div className="flex items-center justify-between gap-2">
                <button
                  type="button"
                  onClick={() => setSelectedArticleId(null)}
                  className="text-xs font-medium text-ink-secondary hover:text-accent flex items-center gap-1"
                >
                  <ChevronLeft className="w-3.5 h-3.5" />
                  All articles ({pageArticles.length})
                </button>
                <button
                  type="button"
                  onClick={() =>
                    attachAssetForAgent({
                      articleId: articleDetail.id,
                      headline: articleDetail.headline,
                      issueDate: inspection?.issue?.issue_date,
                      newspaperName: inspection?.issue?.newspaper_name,
                    })
                  }
                  className="px-2.5 py-1 rounded-lg bg-accent-soft text-accent text-xs font-medium flex items-center gap-1 hover:opacity-90"
                >
                  <MessageSquareText className="w-3.5 h-3.5" />
                  Ask AI
                </button>
              </div>

              <div className="space-y-1.5">
                <div className="flex flex-wrap gap-1.5 text-[11px] font-medium">
                  {articleDetail.section && (
                    <span className="px-2 py-0.5 rounded bg-elevated text-ink-secondary">{articleDetail.section}</span>
                  )}
                  {articleDetail.article_type && (
                    <span className="px-2 py-0.5 rounded bg-accent-soft text-accent capitalize">
                      {articleDetail.article_type.replaceAll('_', ' ')}
                    </span>
                  )}
                </div>
                <h2 className="font-serif text-xl font-bold text-ink leading-snug">
                  {articleDetail.headline}
                </h2>
                {articleDetail.byline_author && (
                  <p className="text-xs text-ink-muted">By {articleDetail.byline_author}</p>
                )}
              </div>

              <div className="text-sm leading-relaxed text-ink-secondary whitespace-pre-line">
                {articleDetail.full_text || articleDetail.summary || 'No body text extracted.'}
              </div>

              {Array.isArray(articleDetail.photos) && articleDetail.photos.length > 0 && (
                <div className="pt-3 border-t border-line space-y-2">
                  <p className="text-xs font-medium text-ink">Photos ({articleDetail.photos.length})</p>
                  {articleDetail.photos.map((ph) => (
                    <div key={ph.id} className="panel p-2.5 space-y-2">
                      <img
                        src={ph.image_url || `/api/photos/${ph.id}/image`}
                        alt={ph.caption || 'Article photo'}
                        className="w-full rounded-lg border border-line"
                      />
                      {ph.caption && <p className="text-xs text-ink-secondary">{ph.caption}</p>}
                      <button
                        type="button"
                        disabled={analyzingPhotoId === ph.id}
                        onClick={() => handleAnalyzePhoto(ph.id)}
                        className="px-2.5 py-1 rounded-md bg-elevated hover:bg-accent-soft hover:text-accent text-xs font-medium inline-flex items-center gap-1 disabled:opacity-50"
                      >
                        <Sparkles className="w-3 h-3" />
                        {analyzingPhotoId === ph.id ? 'Analyzing…' : 'Analyze image'}
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {Array.isArray(articleDetail.tables) && articleDetail.tables.length > 0 && (
                <div className="pt-3 border-t border-line space-y-2">
                  <p className="text-xs font-medium text-ink flex items-center gap-1">
                    <Table className="w-3.5 h-3.5" /> Tables ({articleDetail.tables.length})
                  </p>
                  {articleDetail.tables.map((t) => (
                    <pre key={t.id} className="p-2.5 rounded-lg bg-elevated text-[11px] font-mono overflow-x-auto">
                      {JSON.stringify(t.extracted_json, null, 2)}
                    </pre>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div className="flex-1 overflow-y-auto p-3 space-y-2">
              <div className="flex items-center justify-between px-1 pb-1">
                <h3 className="text-xs font-semibold text-ink-secondary flex items-center gap-1.5">
                  <FileText className="w-3.5 h-3.5" />
                  Page {currentPage?.page_number || selectedPageNumber} articles ({pageArticles.length})
                </h3>
              </div>
              {pageArticles.length === 0 ? (
                <p className="text-xs text-ink-muted p-4 text-center">No articles detected on this page.</p>
              ) : (
                pageArticles.map((art) => (
                  <button
                    key={art.id}
                    type="button"
                    onMouseEnter={() => setHoveredArticleId(art.id)}
                    onMouseLeave={() => setHoveredArticleId(null)}
                    onClick={() => setSelectedArticleId(art.id)}
                    className={`w-full text-left p-3 rounded-xl border transition-colors ${
                      selectedArticleId === art.id
                        ? 'bg-accent-soft border-accent/40'
                        : 'bg-surface border-line hover:border-accent/40 hover:bg-elevated/60'
                    }`}
                  >
                    <p className="font-serif text-sm font-semibold text-ink leading-snug line-clamp-2">
                      {art.headline || 'Untitled item'}
                    </p>
                    <p className="text-[11px] text-ink-muted mt-1 capitalize">
                      {(art.section || art.article_type || 'news').replaceAll('_', ' ')}
                      {art.word_count ? ` · ${art.word_count} words` : ''}
                    </p>
                  </button>
                ))
              )}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
