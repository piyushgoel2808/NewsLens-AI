import React, { useEffect, useState } from 'react';
import {
  Search,
  Upload,
  Newspaper,
  AlertTriangle,
  ArrowUpRight,
  RefreshCw,
  BookOpen,
  Layers,
  Sparkles,
} from 'lucide-react';
import { useActiveHighlight } from '../context/ActiveHighlightContext';
import { deduplicatedFetch } from '../utils/apiDeduplicator';

const STARTER_PROMPTS = [
  'Summarize the front page stories across all editions',
  'Compare coverage of major political stories today',
  'Show articles on page 5 but not page 6',
  'List all Sports articles from the latest edition',
];

export default function HomePage() {
  const { setActiveTab, openIssueInReader, runAgentQuery } = useActiveHighlight();
  const [question, setQuestion] = useState('');
  const [newspapers, setNewspapers] = useState([]);
  const [issues, setIssues] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const loadOverview = async () => {
    setLoading(true);
    setError(null);
    try {
      const [npRes, issRes] = await Promise.all([
        deduplicatedFetch('/api/newspapers'),
        deduplicatedFetch('/api/issues?limit=24'),
      ]);
      setNewspapers(Array.isArray(npRes) ? npRes : []);
      setIssues(Array.isArray(issRes) ? issRes : []);
    } catch (err) {
      setError(err.message || 'Could not reach the backend API.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadOverview();
  }, []);

  const totalArticles = issues.reduce((sum, i) => sum + (Number(i.article_count) || 0), 0);
  const needsReviewCount = issues.filter(
    (i) => Boolean(i.needs_review) || (i.ingestion_status || '').toLowerCase() === 'needs_review'
  ).length;
  const recentIssues = issues.slice(0, 8);

  const handleAsk = (e) => {
    e.preventDefault();
    const q = question.trim();
    if (!q) return;
    runAgentQuery(q);
  };

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-5xl mx-auto px-4 sm:px-6 py-8 sm:py-12 space-y-8">
        {/* Hero Desk: Direct Question Entry */}
        <section className="space-y-5">
          <div className="space-y-2 max-w-2xl">
            <h2 className="font-serif text-3xl sm:text-4xl font-bold tracking-tight text-ink leading-tight">
              Search and compare every edition in your archive
            </h2>
            <p className="text-sm sm:text-base text-ink-secondary">
              Upload daily newspaper PDFs, inspect extracted pages, and ask questions backed by page citations.
            </p>
          </div>

          <form onSubmit={handleAsk} className="panel p-2 flex items-center gap-2 shadow-sm focus-within:border-accent transition-colors">
            <Search className="w-5 h-5 text-ink-muted ml-2 shrink-0" />
            <input
              type="text"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Ask about a headline, topic, page, or compare two newspapers…"
              className="flex-1 bg-transparent py-2.5 text-sm sm:text-base text-ink placeholder:text-ink-muted outline-none min-w-0"
            />
            <button
              type="submit"
              disabled={!question.trim()}
              className="px-4 py-2.5 rounded-lg bg-accent text-white text-sm font-medium hover:opacity-90 disabled:opacity-40 transition-opacity flex items-center gap-1.5 shrink-0"
            >
              <Sparkles className="w-4 h-4" />
              <span>Ask</span>
            </button>
          </form>

          <div className="flex flex-wrap gap-2">
            {STARTER_PROMPTS.map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => runAgentQuery(p)}
                className="px-3 py-1.5 rounded-full text-xs font-medium bg-surface border border-line text-ink-secondary hover:text-accent hover:border-accent transition-colors"
              >
                {p}
              </button>
            ))}
          </div>
        </section>

        {/* Error Banner */}
        {error && (
          <div className="panel p-4 border-danger/40 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 text-sm text-danger">
              <AlertTriangle className="w-4 h-4 shrink-0" />
              <span>Archive data unavailable: {error}</span>
            </div>
            <button
              type="button"
              onClick={loadOverview}
              className="px-3 py-1.5 rounded-lg bg-elevated text-xs font-medium text-ink hover:opacity-90 flex items-center gap-1.5 shrink-0"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              Retry
            </button>
          </div>
        )}

        {/* Live Archive Stats */}
        <section className="grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
          {[
            { label: 'Publications', value: newspapers.length, icon: Newspaper, action: () => setActiveTab('archive') },
            { label: 'Editions indexed', value: issues.length, icon: Layers, action: () => setActiveTab('archive') },
            { label: 'Articles extracted', value: totalArticles, icon: BookOpen, action: () => setActiveTab('reader') },
            {
              label: 'Needs review',
              value: needsReviewCount,
              icon: AlertTriangle,
              warn: needsReviewCount > 0,
              action: () => setActiveTab('archive'),
            },
          ].map((stat) => {
            const Icon = stat.icon;
            return (
              <button
                key={stat.label}
                type="button"
                onClick={stat.action}
                className="panel panel-hover p-4 text-left flex flex-col gap-2"
              >
                <div className="flex items-center justify-between text-ink-muted">
                  <span className="text-xs font-medium">{stat.label}</span>
                  <Icon className={`w-4 h-4 ${stat.warn ? 'text-accent-editorial' : ''}`} />
                </div>
                {loading ? (
                  <div className="h-7 w-14 rounded bg-elevated animate-pulse" />
                ) : (
                  <span
                    className={`text-2xl font-bold font-mono ${
                      stat.warn ? 'text-accent-editorial' : 'text-ink'
                    }`}
                  >
                    {stat.value.toLocaleString()}
                  </span>
                )}
              </button>
            );
          })}
        </section>

        {/* Recent Editions */}
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="font-serif text-xl font-bold text-ink">Recent editions</h3>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setActiveTab('archive')}
                className="text-xs font-medium text-ink-secondary hover:text-accent transition-colors"
              >
                View archive
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('ingest')}
                className="px-3 py-1.5 rounded-lg bg-accent-soft text-accent text-xs font-medium hover:opacity-90 flex items-center gap-1.5"
              >
                <Upload className="w-3.5 h-3.5" />
                Upload PDF
              </button>
            </div>
          </div>

          {loading ? (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {[0, 1, 2, 3].map((i) => (
                <div key={i} className="panel h-24 animate-pulse bg-elevated/60" />
              ))}
            </div>
          ) : recentIssues.length === 0 ? (
            <div className="panel p-8 text-center space-y-3">
              <p className="text-sm font-medium text-ink">No newspaper editions uploaded yet</p>
              <p className="text-xs text-ink-secondary max-w-sm mx-auto">
                Upload a digital or scanned newspaper PDF to extract articles, photos, and searchable citations.
              </p>
              <button
                type="button"
                onClick={() => setActiveTab('ingest')}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium hover:opacity-90"
              >
                <Upload className="w-4 h-4" />
                Upload first edition
              </button>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {recentIssues.map((iss) => {
                const review =
                  Boolean(iss.needs_review) || (iss.ingestion_status || '').toLowerCase() === 'needs_review';
                return (
                  <button
                    key={iss.id}
                    type="button"
                    onClick={() => openIssueInReader(iss.id, 1)}
                    className="panel panel-hover p-4 text-left flex items-start justify-between gap-3 group"
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex items-center gap-2">
                        <span className="font-serif font-bold text-base text-ink truncate">
                          {iss.newspaper_name || 'Unknown paper'}
                        </span>
                        {review && (
                          <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-accent-editorial/15 text-accent-editorial">
                            Needs Review
                          </span>
                        )}
                      </div>
                      <p className="text-xs text-ink-secondary font-mono">
                        {iss.issue_date} · {iss.total_pages || 0} pages · {iss.article_count || 0} articles
                      </p>
                    </div>
                    <ArrowUpRight className="w-4 h-4 text-ink-muted group-hover:text-accent shrink-0 mt-1 transition-colors" />
                  </button>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
