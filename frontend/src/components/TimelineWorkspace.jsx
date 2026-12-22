import React, { useState, useEffect } from 'react';
import { Search, Loader2, AlertTriangle, Calendar, ArrowUpRight } from 'lucide-react';
import { useActiveHighlight } from '../context/ActiveHighlightContext';
import { deduplicatedFetch, apiFetch, getAuthHeaders } from '../utils/apiDeduplicator';

export default function TimelineWorkspace() {
  const { timelineQuery, selectedModel, highlightArticle } = useActiveHighlight();
  const [query, setQuery] = useState(timelineQuery || '');
  const [suggestions, setSuggestions] = useState([]);
  const [viewMode, setViewMode] = useState('spine');
  const [loading, setLoading] = useState(false);
  const [stage, setStage] = useState('');
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    deduplicatedFetch('/api/query/timeline/suggestions')
      .then((res) => {
        if (Array.isArray(res?.suggestions)) {
          setSuggestions(res.suggestions.filter((s) => typeof s === 'string' && s.trim().split(/\s+/).length >= 3).slice(0, 8));
        }
      })
      .catch(() => {});
  }, []);

  const fetchTimeline = async (targetQuery) => {
    const q = (targetQuery ?? query).trim();
    if (!q) return;
    setLoading(true);
    setError(null);
    setStage('Building storyline…');
    try {
      const res = await fetch('/api/query/timeline/stream', {
        method: 'POST',
        headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ query: q, model: selectedModel, model_override: selectedModel, use_cache: true }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buf = '';
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const blocks = buf.split('\n\n');
        buf = blocks.pop() || '';
        for (const block of blocks) {
          const ev = block.match(/^event:\s*(\S+)/m)?.[1] || 'message';
          const dm = block.match(/^data:\s*(.+)$/ms);
          if (!dm) continue;
          try {
            const payload = JSON.parse(dm[1]);
            if (ev === 'stage') setStage(payload.message || payload.stage || 'Working…');
            else if (ev === 'result') setData(payload);
            else if (ev === 'error') throw new Error(payload.error || 'Timeline failed');
          } catch {
            // skip malformed chunk
          }
        }
      }
    } catch (streamErr) {
      try {
        const fallback = await apiFetch('/api/query/timeline', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ query: q, model: selectedModel, model_override: selectedModel, use_cache: true }),
        });
        if (!fallback.ok) throw new Error(`HTTP ${fallback.status}`);
        setData(await fallback.json());
      } catch {
        setError(streamErr.message || 'Could not build timeline.');
      }
    } finally {
      setLoading(false);
      setStage('');
    }
  };

  useEffect(() => {
    if (timelineQuery) {
      setQuery(timelineQuery);
      fetchTimeline(timelineQuery);
    }
  }, [timelineQuery]);

  const dateGroups = Array.isArray(data?.date_groups) ? data.date_groups : [];

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-5xl mx-auto p-4 sm:p-6 space-y-6">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            fetchTimeline();
          }}
          className="flex flex-wrap gap-2"
        >
          <div className="relative flex-1 min-w-[220px]">
            <Search className="w-4 h-4 text-ink-muted absolute left-3 top-3" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Trace how a story evolved across editions…"
              className="w-full h-10 pl-9 pr-3 rounded-xl bg-surface border border-line focus:border-accent text-sm text-ink placeholder:text-ink-muted outline-none"
            />
          </div>
          <button
            type="submit"
            disabled={loading || !query.trim()}
            className="h-10 px-4 rounded-xl bg-accent text-white text-sm font-medium hover:opacity-90 disabled:opacity-40"
          >
            {loading ? 'Tracing…' : 'Trace'}
          </button>
          {dateGroups.length > 0 && (
            <div className="flex rounded-xl border border-line bg-surface p-0.5 text-xs">
              {['spine', 'grid'].map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setViewMode(m)}
                  className={`px-3 py-1.5 rounded-lg capitalize font-medium ${
                    viewMode === m ? 'bg-accent-soft text-accent' : 'text-ink-secondary'
                  }`}
                >
                  {m}
                </button>
              ))}
            </div>
          )}
        </form>

        {suggestions.length > 0 && !data && !loading && (
          <div className="flex flex-wrap gap-2">
            {suggestions.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => {
                  setQuery(s);
                  fetchTimeline(s);
                }}
                className="px-3 py-1.5 rounded-full bg-surface border border-line text-xs text-ink-secondary hover:border-accent hover:text-accent transition-colors"
              >
                {s}
              </button>
            ))}
          </div>
        )}

        {loading && (
          <div className="panel p-8 flex items-center justify-center gap-2 text-sm text-ink-secondary">
            <Loader2 className="w-4 h-4 animate-spin text-accent" />
            <span>{stage || 'Tracing coverage…'}</span>
          </div>
        )}

        {error && (
          <div className="panel p-4 border-danger/40 text-sm text-danger flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {!loading && dateGroups.length > 0 && (
          <div className="space-y-6">
            {data?.summary && (
              <div className="panel p-4 sm:p-5 text-sm leading-relaxed text-ink-secondary">
                {data.summary}
              </div>
            )}

            <div className={viewMode === 'spine' ? 'relative pl-6 border-l-2 border-line space-y-6' : 'space-y-6'}>
              {dateGroups.map((group) => (
                <div key={group.date} className="space-y-2.5 relative">
                  {viewMode === 'spine' && (
                    <span className="absolute -left-[31px] top-1 w-3 h-3 rounded-full bg-accent ring-4 ring-canvas" />
                  )}
                  <div className="flex items-center gap-2">
                    <Calendar className="w-3.5 h-3.5 text-accent" />
                    <span className="font-mono text-xs font-semibold text-ink">{group.date}</span>
                    {group.synthesis && (
                      <span className="text-xs text-ink-muted truncate">— {group.synthesis}</span>
                    )}
                  </div>

                  <div className={viewMode === 'grid' ? 'grid grid-cols-1 md:grid-cols-2 gap-3' : 'space-y-2'}>
                    {(group.articles || []).map((art, i) => (
                      <button
                        key={art.article_id || i}
                        type="button"
                        onClick={() =>
                          highlightArticle(art.issue_id, art.page_number || art.pages?.[0] || 1, art.article_id, art.bboxes || [])
                        }
                        className="panel panel-hover p-3.5 w-full text-left flex items-start justify-between gap-3 group"
                      >
                        <div className="min-w-0 space-y-1">
                          <p className="font-serif text-sm font-semibold text-ink leading-snug">{art.headline}</p>
                          <p className="text-xs text-ink-muted font-mono">
                            {art.newspaper_name} · p.{art.page_number || art.pages?.[0] || 1}
                          </p>
                          {(art.summary || art.snippet) && (
                            <p className="text-xs text-ink-secondary line-clamp-2">{art.summary || art.snippet}</p>
                          )}
                        </div>
                        <ArrowUpRight className="w-4 h-4 text-ink-muted group-hover:text-accent shrink-0" />
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
