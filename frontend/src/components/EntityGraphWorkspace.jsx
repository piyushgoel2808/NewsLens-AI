import React, { useState, useEffect, useMemo } from 'react';
import { Search, Loader2, MessageSquareText, AlertTriangle } from 'lucide-react';
import { useActiveHighlight } from '../context/ActiveHighlightContext';
import { apiFetch } from '../utils/apiDeduplicator';

const SUGGESTIONS = ['RBI', 'Tata', 'Reliance', 'SEBI', 'Supreme Court', 'India'];

const typeColor = (type = '') => {
  const t = type.toLowerCase();
  if (t.includes('person') || t.includes('per')) return '#0369A1';
  if (t.includes('org') || t.includes('comp')) return '#0F766E';
  if (t.includes('loc') || t.includes('gpe')) return '#B45309';
  return '#6D28D9';
};

export default function EntityGraphWorkspace() {
  const { runAgentQuery } = useActiveHighlight();
  const [query, setQuery] = useState('RBI');
  const [depth, setDepth] = useState(2);
  const [filterType, setFilterType] = useState('all');
  const [graph, setGraph] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const loadGraph = async (target = query) => {
    const q = target.trim();
    if (!q) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch(
        `/api/entities/${encodeURIComponent(q)}/graph?depth=${depth}&min_cooccurrence=1&top_neighbors=16`
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setGraph(data);
      setSelectedId(data?.nodes?.[0]?.id ?? data?.nodes?.[0]?.name ?? null);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadGraph();
  }, [depth]);

  const nodes = useMemo(() => {
    const raw = Array.isArray(graph?.nodes) ? graph.nodes : [];
    return raw.filter((n) => {
      if (filterType === 'all') return true;
      const t = (n.type || '').toLowerCase();
      if (filterType === 'person') return t.includes('person') || t.includes('per');
      if (filterType === 'org') return t.includes('org') || t.includes('comp');
      if (filterType === 'loc') return t.includes('loc') || t.includes('gpe');
      return true;
    });
  }, [graph, filterType]);

  // Deterministic radial layout (no heavy D3 dependency needed!)
  const layout = useMemo(() => {
    const cx = 360;
    const cy = 240;
    const map = new Map();
    nodes.forEach((n, idx) => {
      const key = n.id ?? n.name;
      if (idx === 0) {
        map.set(key, { x: cx, y: cy, r: 22, node: n });
      } else {
        const ring = idx <= 7 ? 125 : 195;
        const count = idx <= 7 ? Math.min(7, nodes.length - 1) : Math.max(1, nodes.length - 8);
        const pos = idx <= 7 ? idx - 1 : idx - 8;
        const angle = (pos / count) * Math.PI * 2 - Math.PI / 2;
        map.set(key, {
          x: cx + Math.cos(angle) * ring,
          y: cy + Math.sin(angle) * ring,
          r: Math.max(10, Math.min(18, 9 + (n.mention_count || n.weight || 1))),
          node: n,
        });
      }
    });
    return map;
  }, [nodes]);

  const edges = useMemo(() => {
    const raw = Array.isArray(graph?.edges) ? graph.edges : [];
    return raw.filter((e) => layout.has(e.source) && layout.has(e.target));
  }, [graph, layout]);

  const selectedNode = selectedId ? layout.get(selectedId)?.node : null;

  return (
    <div className="h-full flex flex-col min-h-0">
      <div className="px-4 py-2.5 bg-surface border-b border-line flex flex-wrap items-center gap-2 shrink-0">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            loadGraph();
          }}
          className="flex items-center gap-2"
        >
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-ink-muted absolute left-2.5 top-2.5" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search entity…"
              className="h-8 pl-8 pr-3 rounded-lg bg-elevated border border-line text-xs text-ink outline-none focus:border-accent w-48"
            />
          </div>
          <button type="submit" className="h-8 px-3 rounded-lg bg-accent text-white text-xs font-medium hover:opacity-90">
            Explore
          </button>
        </form>

        <div className="flex items-center gap-1">
          {[
            ['all', 'All'],
            ['org', 'Orgs'],
            ['person', 'People'],
            ['loc', 'Places'],
          ].map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setFilterType(id)}
              className={`h-7 px-2.5 rounded-md text-xs font-medium border ${
                filterType === id ? 'bg-accent-soft border-accent/40 text-accent' : 'border-line text-ink-secondary'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <label className="flex items-center gap-1.5 text-xs text-ink-secondary ml-auto">
          Depth
          <select
            value={depth}
            onChange={(e) => setDepth(Number(e.target.value))}
            className="h-7 px-2 rounded-md bg-elevated border border-line text-xs text-ink"
          >
            <option value={1}>1 hop</option>
            <option value={2}>2 hops</option>
            <option value={3}>3 hops</option>
          </select>
        </label>
      </div>

      <div className="px-4 py-1.5 bg-surface border-b border-line flex items-center gap-1.5 overflow-x-auto no-scrollbar shrink-0">
        {SUGGESTIONS.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => {
              setQuery(s);
              loadGraph(s);
            }}
            className="px-2.5 py-0.5 rounded-full text-[11px] bg-elevated hover:bg-accent-soft hover:text-accent text-ink-secondary whitespace-nowrap"
          >
            {s}
          </button>
        ))}
      </div>

      {error && (
        <div className="px-4 py-2 bg-danger/10 text-danger text-xs flex items-center gap-2">
          <AlertTriangle className="w-3.5 h-3.5" />
          <span>{error}</span>
        </div>
      )}

      <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
        <div className="flex-1 min-h-0 flex items-center justify-center bg-canvas p-4 overflow-auto">
          {loading ? (
            <div className="flex items-center gap-2 text-sm text-ink-muted">
              <Loader2 className="w-4 h-4 animate-spin text-accent" />
              Loading connections…
            </div>
          ) : nodes.length === 0 ? (
            <p className="text-sm text-ink-muted">No connections found for “{query}”. Try another entity above.</p>
          ) : (
            <svg viewBox="0 0 720 480" className="w-full max-w-3xl h-auto">
              {edges.map((e, i) => {
                const a = layout.get(e.source);
                const b = layout.get(e.target);
                const active = selectedId && (e.source === selectedId || e.target === selectedId);
                return (
                  <line
                    key={i}
                    x1={a.x}
                    y1={a.y}
                    x2={b.x}
                    y2={b.y}
                    stroke="var(--border-subtle)"
                    strokeOpacity={active ? 1 : 0.45}
                    strokeWidth={active ? 2.5 : 1.2}
                  />
                );
              })}
              {[...layout.entries()].map(([key, item]) => {
                const active = key === selectedId;
                const col = typeColor(item.node.type);
                return (
                  <g
                    key={key}
                    onClick={() => setSelectedId(key)}
                    className="cursor-pointer"
                  >
                    <circle
                      cx={item.x}
                      cy={item.y}
                      r={item.r + (active ? 4 : 0)}
                      fill={col}
                      fillOpacity={active ? 0.95 : 0.78}
                      stroke={active ? 'var(--text-primary)' : 'var(--bg-surface)'}
                      strokeWidth={active ? 2.5 : 1.5}
                    />
                    <text
                      x={item.x}
                      y={item.y + item.r + 14}
                      textAnchor="middle"
                      fontSize="11"
                      fontWeight={active ? '600' : '500'}
                      fill="var(--text-primary)"
                    >
                      {(item.node.label || item.node.name || '').slice(0, 18)}
                    </text>
                  </g>
                );
              })}
            </svg>
          )}
        </div>

        <aside className="w-full lg:w-72 border-t lg:border-t-0 lg:border-l border-line bg-surface p-4 overflow-y-auto shrink-0 space-y-3">
          {selectedNode ? (
            <>
              <div className="space-y-1">
                <span className="text-[11px] font-medium px-2 py-0.5 rounded bg-elevated text-ink-secondary">
                  {selectedNode.type || 'Entity'}
                </span>
                <h3 className="font-serif text-lg font-bold text-ink">
                  {selectedNode.label || selectedNode.name}
                </h3>
                {selectedNode.mention_count != null && (
                  <p className="text-xs text-ink-muted font-mono">
                    {selectedNode.mention_count} mentions across archive
                  </p>
                )}
              </div>
              <button
                type="button"
                onClick={() =>
                  runAgentQuery(`What did the newspapers report about ${selectedNode.label || selectedNode.name}?`)
                }
                className="w-full h-9 rounded-lg bg-accent text-white text-xs font-medium hover:opacity-90 flex items-center justify-center gap-1.5"
              >
                <MessageSquareText className="w-3.5 h-3.5" />
                Ask AI about this entity
              </button>
            </>
          ) : (
            <p className="text-xs text-ink-muted">Click any node to inspect its details and ask questions about it.</p>
          )}
        </aside>
      </div>
    </div>
  );
}
