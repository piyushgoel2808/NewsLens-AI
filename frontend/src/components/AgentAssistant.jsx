import React, { useState, useRef, useEffect } from 'react';
import {
  Send,
  ChevronDown,
  ChevronRight,
  Globe,
  Trash2,
  Copy,
  Check,
  X,
  AlertTriangle,
  Newspaper,
  Sparkles,
  Loader2,
} from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useActiveHighlight } from '../context/ActiveHighlightContext';
import { getAuthHeaders } from '../utils/apiDeduplicator';
import ModelPickerPopover from './ModelPickerPopover';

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

const isAbsenceDetected = (text) =>
  Boolean(text) && ABSENCE_KEYWORDS.some((kw) => text.toLowerCase().includes(kw));

const sanitizeCitationSyntax = (text) => {
  if (!text) return '';
  let cleaned = text.replace(
    /\[\s*\{?([^{},\]]+)\}?\s*,\s*\{?([^{},\]]+)\}?\s*,\s*(?:Page\s*|p\.\s*)?(\d+)(?:,\s*["'“]([^"'”\]]+)["'”])?\s*\]/gi,
    (_m, pub, _date, page, headline) => {
      const cleanPub = pub.replace(/[{}]/g, '').trim();
      const cleanHl = (headline || '').replace(/[{}]/g, '').trim();
      return `[${cleanPub} · p.${page}](#cite:pub=${encodeURIComponent(cleanPub)}&page=${page}&hl=${encodeURIComponent(cleanHl)})`;
    }
  );
  return cleaned.replace(/\[\s*\{([^}]+)\}\s*\]/g, '[$1]');
};

const splitThoughtAndAnswer = (text) => {
  if (!text) return ['', ''];
  if (!text.includes('<think>')) return ['', text.trim()];
  if (text.includes('</think>')) {
    const match = text.match(/<think>([\s\S]*?)<\/think>([\s\S]*)/i);
    if (match && match[2].trim()) return [match[1].trim(), match[2].trim()];
  }
  const after = text.split('<think>').slice(1).join('<think>');
  const idx = after.search(
    /\n\s*(?:#{1,4}\s+|Based on|According to|In conclusion|In summary|Summary:|Answer:|Draft:|Executive Summary)/i
  );
  return idx !== -1 ? [after.slice(0, idx).trim(), after.slice(idx).trim()] : [after.trim(), ''];
};

const extractExplorationPills = (text) => {
  if (!text) return [];
  const pills = [];
  for (const line of text.split('\n')) {
    const m = line.match(
      /^\s*(?:>|-|\*|\d+\.)\s*(?:💡\s*)?(?:Explore|Follow-up|Explore Further|Explore angle):\s*(.+)$/i
    );
    if (m && m[1]) {
      const clean = m[1].trim().replace(/^["'`]|["'`]$/g, '');
      if (clean.length > 5 && !pills.includes(clean)) pills.push(clean);
    }
  }
  return pills;
};

const QUICK_PROMPTS = [
  'Summarize the top stories from all newspapers',
  'Compare front pages across editions',
  'Show articles on page 5 but not page 6',
  'Which newspapers covered economic policy?',
];

export default function AgentAssistant() {
  const {
    chatMessages,
    setChatMessages,
    selectedModel,
    setSelectedModel,
    highlightArticle,
    activeAttachedAsset,
    clearAttachedAsset,
    pendingQuery,
    setPendingQuery,
  } = useActiveHighlight();

  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [stageText, setStageText] = useState('');
  const [enableWebSearch, setEnableWebSearch] = useState(false);
  const [expandedThoughts, setExpandedThoughts] = useState({});
  const [copiedIdx, setCopiedIdx] = useState(null);
  const endRef = useRef(null);
  const abortRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [chatMessages, stageText]);

  useEffect(() => {
    if (pendingQuery && !streaming) {
      const q = pendingQuery;
      setPendingQuery('');
      sendQuery(q);
    }
  }, [pendingQuery]);

  const handleCitationClick = (href, citations = []) => {
    if (!href || !href.startsWith('#cite:')) return;
    const params = new URLSearchParams(href.slice('#cite:'.length));
    const pub = (params.get('pub') || '').toLowerCase();
    const page = Number(params.get('page')) || 1;
    const hl = (params.get('hl') || '').toLowerCase();
    const match =
      citations.find(
        (c) =>
          (pub && (c.newspaper_name || '').toLowerCase().includes(pub)) &&
          Number(c.page_number) === page &&
          (!hl || (c.headline || '').toLowerCase().includes(hl.slice(0, 20)))
      ) ||
      citations.find((c) => pub && (c.newspaper_name || '').toLowerCase().includes(pub) && Number(c.page_number) === page) ||
      citations.find((c) => Number(c.page_number) === page);

    if (match) {
      highlightArticle(match.issue_id, match.page_number || page, match.article_id, match.bboxes || []);
    }
  };

  const sendQuery = async (overrideText) => {
    const query = (overrideText ?? input).trim();
    if (!query || streaming) return;
    setInput('');
    setStreaming(true);
    setStageText('Planning query…');

    const history = chatMessages
      .filter((m) => !m.isStreaming && m.content)
      .slice(-6)
      .map((m) => ({ role: m.role, content: m.content }));

    const assistantPlaceholder = {
      role: 'assistant',
      content: '',
      citations: [],
      isStreaming: true,
      error: null,
    };

    setChatMessages((prev) => [...prev, { role: 'user', content: query }, assistantPlaceholder]);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const response = await fetch('/api/query/stream', {
        method: 'POST',
        headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
        signal: controller.signal,
        body: JSON.stringify({
          query,
          chat_history: history,
          effective_model: selectedModel,
          enable_web_search: enableWebSearch,
          attached_article_id: activeAttachedAsset?.articleId || null,
          attached_photo_id: activeAttachedAsset?.photoId || null,
          attached_issue_date: activeAttachedAsset?.issueDate || null,
          attached_newspaper_name: activeAttachedAsset?.newspaperName || null,
        }),
      });

      if (!response.ok) {
        const detail = await response.text().catch(() => '');
        throw new Error(`HTTP ${response.status}${detail ? `: ${detail.slice(0, 140)}` : ''}`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split('\n\n');
        buffer = blocks.pop() || '';

        for (const block of blocks) {
          if (!block.trim()) continue;
          const evMatch = block.match(/^event:\s*(\S+)/m);
          const dataMatch = block.match(/^data:\s*(.+)$/ms);
          if (!dataMatch) continue;
          const ev = evMatch ? evMatch[1] : 'message';
          let payload;
          try {
            payload = JSON.parse(dataMatch[1]);
          } catch {
            continue;
          }

          if (ev === 'stage') {
            setStageText(payload.message || payload.stage || 'Working…');
          } else if (ev === 'token') {
            const delta = typeof payload === 'string' ? payload : payload.token || payload.delta || '';
            if (delta) {
              setChatMessages((prev) => {
                const copy = [...prev];
                const last = { ...copy[copy.length - 1] };
                last.content = (last.content || '') + delta;
                copy[copy.length - 1] = last;
                return copy;
              });
            }
          } else if (ev === 'citations') {
            const cites = Array.isArray(payload) ? payload : payload.citations || [];
            setChatMessages((prev) => {
              const copy = [...prev];
              copy[copy.length - 1] = { ...copy[copy.length - 1], citations: cites };
              return copy;
            });
          } else if (ev === 'done' || ev === 'final') {
            setChatMessages((prev) => {
              const copy = [...prev];
              const last = { ...copy[copy.length - 1], isStreaming: false };
              if (payload.answer && !last.content) last.content = payload.answer;
              if (Array.isArray(payload.citations) && payload.citations.length > 0) {
                last.citations = payload.citations;
              }
              if (payload.latency_ms) last.latency_ms = payload.latency_ms;
              copy[copy.length - 1] = last;
              return copy;
            });
          } else if (ev === 'error') {
            throw new Error(payload.error || payload.detail || 'Stream error');
          }
        }
      }
    } catch (err) {
      if (err.name !== 'AbortError') {
        setChatMessages((prev) => {
          const copy = [...prev];
          copy[copy.length - 1] = {
            ...copy[copy.length - 1],
            isStreaming: false,
            error: err.message || 'Request failed.',
          };
          return copy;
        });
      }
    } finally {
      setChatMessages((prev) => {
        const copy = [...prev];
        if (copy.length > 0 && copy[copy.length - 1].isStreaming) {
          copy[copy.length - 1] = { ...copy[copy.length - 1], isStreaming: false };
        }
        return copy;
      });
      setStreaming(false);
      setStageText('');
      abortRef.current = null;
    }
  };

  const stopStream = () => abortRef.current?.abort();

  const clearChat = () => {
    setChatMessages([
      {
        role: 'assistant',
        content: 'Conversation cleared. Ask a new question across your uploaded editions.',
        isStreaming: false,
      },
    ]);
  };

  const copyText = (text, idx) => {
    navigator.clipboard?.writeText(text).then(() => {
      setCopiedIdx(idx);
      setTimeout(() => setCopiedIdx(null), 1600);
    });
  };

  return (
    <div className="h-full flex flex-col min-h-0">
      {/* Compact Toolbar */}
      <div className="px-4 py-2.5 bg-surface border-b border-line flex items-center justify-between gap-3 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <ModelPickerPopover value={selectedModel} onChange={setSelectedModel} compact />
          <button
            type="button"
            onClick={() => setEnableWebSearch((v) => !v)}
            className={`h-8 px-2.5 rounded-lg border text-xs font-medium flex items-center gap-1.5 transition-colors ${
              enableWebSearch
                ? 'bg-accent-soft border-accent/40 text-accent'
                : 'bg-surface border-line text-ink-secondary hover:bg-elevated'
            }`}
            title="Allow web search fallback when archive has no answer"
          >
            <Globe className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">Web fallback</span>
          </button>
        </div>

        <button
          type="button"
          onClick={clearChat}
          className="h-8 px-2.5 rounded-lg text-xs font-medium text-ink-secondary hover:text-danger hover:bg-elevated flex items-center gap-1.5 transition-colors"
        >
          <Trash2 className="w-3.5 h-3.5" />
          <span className="hidden sm:inline">Clear</span>
        </button>
      </div>

      {/* Messages */}
      <div className="flex-1 overflow-y-auto px-4 py-6">
        <div className="max-w-3xl mx-auto space-y-5">
          {chatMessages.map((msg, idx) => {
            const isUser = msg.role === 'user';
            const [thought, rawAnswer] = isUser ? ['', msg.content] : splitThoughtAndAnswer(msg.content);
            const cleanAnswer = sanitizeCitationSyntax(rawAnswer);
            const absence = !isUser && isAbsenceDetected(rawAnswer);
            const citations = !absence && Array.isArray(msg.citations) ? msg.citations : [];
            const explorePills = !isUser && !msg.isStreaming ? extractExplorationPills(rawAnswer) : [];
            const thoughtOpen = Boolean(expandedThoughts[idx]);

            return (
              <div key={idx} className={`flex ${isUser ? 'justify-end' : 'justify-start'}`}>
                <div
                  className={
                    isUser
                      ? 'max-w-[82%] px-4 py-2.5 rounded-2xl rounded-br-sm bg-accent text-white text-sm leading-relaxed'
                      : 'w-full panel p-4 sm:p-5 space-y-3'
                  }
                >
                  {isUser ? (
                    <p className="whitespace-pre-wrap">{msg.content}</p>
                  ) : (
                    <>
                      {thought && (
                        <button
                          type="button"
                          onClick={() => setExpandedThoughts((p) => ({ ...p, [idx]: !p[idx] }))}
                          className="text-xs font-medium text-ink-muted hover:text-ink flex items-center gap-1"
                        >
                          {thoughtOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                          <span>{thoughtOpen ? 'Hide reasoning' : 'Show reasoning'}</span>
                        </button>
                      )}
                      {thoughtOpen && thought && (
                        <pre className="p-3 rounded-lg bg-elevated text-xs text-ink-secondary whitespace-pre-wrap font-mono overflow-x-auto">
                          {thought}
                        </pre>
                      )}

                      {msg.error ? (
                        <div className="flex items-start gap-2 text-sm text-danger">
                          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
                          <span>Request failed: {msg.error}</span>
                        </div>
                      ) : cleanAnswer ? (
                        <div className="text-sm leading-relaxed text-ink space-y-2 [&_h1]:font-serif [&_h1]:text-lg [&_h1]:font-bold [&_h2]:font-serif [&_h2]:text-base [&_h2]:font-bold [&_h3]:font-semibold [&_ul]:list-disc [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:pl-5 [&_table]:w-full [&_table]:text-xs [&_table]:border-collapse [&_th]:border [&_th]:border-line [&_th]:bg-elevated [&_th]:px-2 [&_th]:py-1.5 [&_td]:border [&_td]:border-line [&_td]:px-2 [&_td]:py-1.5 [&_a]:text-accent [&_a]:underline [&_a]:underline-offset-2 [&_code]:bg-elevated [&_code]:px-1 [&_code]:rounded">
                          <ReactMarkdown
                            remarkPlugins={[remarkGfm]}
                            components={{
                              a: ({ href, children }) =>
                                href?.startsWith('#cite:') ? (
                                  <button
                                    type="button"
                                    onClick={() => handleCitationClick(href, citations)}
                                    className="inline-flex items-center gap-1 px-1.5 py-0.5 mx-0.5 rounded bg-accent-soft text-accent text-xs font-medium hover:opacity-85 transition-opacity"
                                  >
                                    <Newspaper className="w-3 h-3" />
                                    {children}
                                  </button>
                                ) : (
                                  <a href={href} target="_blank" rel="noreferrer">
                                    {children}
                                  </a>
                                ),
                            }}
                          >
                            {cleanAnswer}
                          </ReactMarkdown>
                        </div>
                      ) : msg.isStreaming ? (
                        <div className="flex items-center gap-2 text-xs text-ink-muted">
                          <Loader2 className="w-3.5 h-3.5 animate-spin text-accent" />
                          <span>{stageText || 'Thinking…'}</span>
                        </div>
                      ) : null}

                      {citations.length > 0 && (
                        <div className="pt-2 border-t border-line space-y-1.5">
                          <p className="text-[11px] font-medium text-ink-muted">
                            Sources ({citations.length})
                          </p>
                          <div className="flex flex-wrap gap-1.5">
                            {citations.slice(0, 10).map((c, ci) => (
                              <button
                                key={ci}
                                type="button"
                                onClick={() =>
                                  highlightArticle(c.issue_id, c.page_number, c.article_id, c.bboxes || [])
                                }
                                className="px-2.5 py-1 rounded-lg bg-elevated hover:bg-accent-soft border border-line hover:border-accent/40 text-xs text-ink-secondary hover:text-accent transition-colors text-left max-w-[260px] truncate"
                                title={c.headline || c.newspaper_name}
                              >
                                {c.newspaper_name} · p.{c.page_number}
                                {c.printed_page_number && String(c.printed_page_number) !== String(c.page_number)
                                  ? ` (printed ${c.printed_page_number})`
                                  : ''}
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      {explorePills.length > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {explorePills.map((pill) => (
                            <button
                              key={pill}
                              type="button"
                              onClick={() => sendQuery(pill)}
                              className="px-2.5 py-1 rounded-full border border-line bg-surface hover:border-accent text-xs text-ink-secondary hover:text-accent transition-colors flex items-center gap-1"
                            >
                              <Sparkles className="w-3 h-3" />
                              {pill}
                            </button>
                          ))}
                        </div>
                      )}

                      {!msg.isStreaming && rawAnswer && (
                        <div className="flex items-center justify-between pt-1 text-[11px] text-ink-muted">
                          <span>{msg.latency_ms ? `${(msg.latency_ms / 1000).toFixed(1)}s` : ''}</span>
                          <button
                            type="button"
                            onClick={() => copyText(rawAnswer, idx)}
                            className="inline-flex items-center gap-1 hover:text-ink transition-colors"
                          >
                            {copiedIdx === idx ? <Check className="w-3 h-3 text-accent-teal" /> : <Copy className="w-3 h-3" />}
                            <span>{copiedIdx === idx ? 'Copied' : 'Copy'}</span>
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            );
          })}

          {chatMessages.length <= 1 && !streaming && (
            <div className="flex flex-wrap gap-2 justify-center pt-2">
              {QUICK_PROMPTS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => sendQuery(q)}
                  className="px-3 py-1.5 rounded-full bg-surface border border-line text-xs text-ink-secondary hover:border-accent hover:text-accent transition-colors"
                >
                  {q}
                </button>
              ))}
            </div>
          )}
          <div ref={endRef} />
        </div>
      </div>

      {/* Composer */}
      <div className="p-3 sm:p-4 bg-surface border-t border-line shrink-0">
        <div className="max-w-3xl mx-auto space-y-2">
          {activeAttachedAsset && (
            <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-lg bg-accent-soft text-accent text-xs font-medium">
              <span>Attached: {activeAttachedAsset.headline || `Visual #${activeAttachedAsset.photoId || activeAttachedAsset.articleId}`}</span>
              <button type="button" onClick={clearAttachedAsset} aria-label="Remove attachment">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              sendQuery();
            }}
            className="flex items-end gap-2"
          >
            <textarea
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  sendQuery();
                }
              }}
              placeholder="Ask a question across your newspaper archive…"
              className="flex-1 resize-none max-h-36 px-3.5 py-2.5 rounded-xl bg-elevated border border-line focus:border-accent focus:bg-surface text-sm text-ink placeholder:text-ink-muted outline-none transition-colors"
            />
            {streaming ? (
              <button
                type="button"
                onClick={stopStream}
                className="h-10 px-4 rounded-xl bg-danger text-white text-sm font-medium hover:opacity-90 shrink-0"
              >
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim()}
                className="h-10 px-4 rounded-xl bg-accent text-white text-sm font-medium hover:opacity-90 disabled:opacity-40 flex items-center gap-1.5 shrink-0"
              >
                <Send className="w-4 h-4" />
                <span className="hidden sm:inline">Send</span>
              </button>
            )}
          </form>
        </div>
      </div>
    </div>
  );
}
