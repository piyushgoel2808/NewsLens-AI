import React, { Suspense, lazy, useEffect, useState } from 'react';
import {
  Newspaper,
  MessageSquareText,
  Layers,
  SlidersHorizontal,
  Upload,
  GitBranch,
  Network,
  LayoutGrid,
  Moon,
  Sun,
  Search,
  PanelLeftClose,
  PanelLeftOpen,
} from 'lucide-react';
import { ActiveHighlightProvider, useActiveHighlight } from './context/ActiveHighlightContext';
import { ModelConfigProvider, useModelConfig } from './context/ModelConfigContext';

// Code-split every workspace so initial bundle stays tiny and fast.
const HomePage = lazy(() => import('./components/HomePage'));
const BroadsheetReader = lazy(() => import('./components/BroadsheetReader'));
const AgentAssistant = lazy(() => import('./components/AgentAssistant'));
const TimelineWorkspace = lazy(() => import('./components/TimelineWorkspace'));
const EntityGraphWorkspace = lazy(() => import('./components/EntityGraphWorkspace'));
const ArchiveExplorer = lazy(() => import('./components/ArchiveExplorer'));
const UploadTrigger = lazy(() => import('./components/UploadTrigger'));
const ModelSettingsStudio = lazy(() => import('./components/ModelSettingsStudio'));

const NAV_ITEMS = [
  { id: 'home', label: 'Overview', icon: LayoutGrid, shortcut: '⌘1' },
  { id: 'reader', label: 'Reader', icon: Newspaper, shortcut: '⌘2' },
  { id: 'agent', label: 'AI Newsroom', icon: MessageSquareText, shortcut: '⌘3' },
  { id: 'timeline', label: 'Timeline', icon: GitBranch, shortcut: '⌘4' },
  { id: 'graph', label: 'Entity Graph', icon: Network, shortcut: '⌘5' },
  { id: 'archive', label: 'Archive', icon: Layers, shortcut: '⌘6' },
  { id: 'ingest', label: 'Upload', icon: Upload, shortcut: '⌘7' },
];

function WorkspaceFallback() {
  return (
    <div className="h-full w-full p-6 space-y-4 animate-pulse">
      <div className="h-8 w-56 rounded-lg bg-elevated" />
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="h-28 rounded-xl bg-elevated" />
        <div className="h-28 rounded-xl bg-elevated" />
        <div className="h-28 rounded-xl bg-elevated" />
      </div>
      <div className="h-72 rounded-xl bg-elevated" />
    </div>
  );
}

function MainApp() {
  const { activeTab, setActiveTab, runAgentQuery } = useActiveHighlight();
  const { theme, toggleTheme, selectedModel, taskBindings, activePreset } = useModelConfig();
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [quickQuery, setQuickQuery] = useState('');
  const quickInputRef = React.useRef(null);

  useEffect(() => {
    const map = {
      '1': 'home',
      '2': 'reader',
      '3': 'agent',
      '4': 'timeline',
      '5': 'graph',
      '6': 'archive',
      '7': 'ingest',
    };
    const onKey = (e) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey) {
        if (map[e.key]) {
          e.preventDefault();
          setActiveTab(map[e.key]);
        } else if (e.key.toLowerCase() === 'k') {
          e.preventDefault();
          quickInputRef.current?.focus();
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [setActiveTab]);

  const activeNav = [...NAV_ITEMS, { id: 'settings', label: 'Models' }].find((i) => i.id === activeTab);
  const activeLlm = selectedModel || taskBindings?.answerer || 'gemini_flash';
  const isLocal = activeLlm.startsWith('ollama') || activeLlm.startsWith('local') || activeLlm.startsWith('laptop:');
  const modeLabel = isLocal ? 'Local' : activePreset === 'cloud_hybrid' ? 'Hybrid' : 'Cloud';
  const modelShort = activeLlm.replace(/^(ollama_|laptop:)/, '').replaceAll('_', ' ');

  const submitQuickAsk = (e) => {
    e.preventDefault();
    const q = quickQuery.trim();
    if (!q) return;
    setQuickQuery('');
    runAgentQuery(q);
  };

  return (
    <div className="h-screen h-[100dvh] bg-canvas text-ink flex overflow-hidden">
      {/* Left Navigation Rail (Desktop) */}
      <aside
        className={`hidden md:flex flex-col bg-surface border-r border-line shrink-0 transition-[width] duration-150 ${
          sidebarOpen ? 'w-52' : 'w-16'
        }`}
      >
        <div className="h-14 px-3 flex items-center justify-between border-b border-line shrink-0">
          <button
            type="button"
            onClick={() => setActiveTab('home')}
            className="flex items-center gap-2.5 min-w-0"
            title="NewsLens AI Overview"
          >
            <span className="w-8 h-8 rounded-lg bg-accent text-white flex items-center justify-center shrink-0">
              <Newspaper className="w-4 h-4" />
            </span>
            {sidebarOpen && (
              <span className="font-serif font-bold text-base tracking-tight text-ink truncate">
                NewsLens
              </span>
            )}
          </button>
          {sidebarOpen && (
            <button
              type="button"
              onClick={() => setSidebarOpen(false)}
              className="p-1 rounded-md text-ink-muted hover:text-ink hover:bg-elevated"
              title="Collapse sidebar"
              aria-label="Collapse sidebar"
            >
              <PanelLeftClose className="w-4 h-4" />
            </button>
          )}
        </div>

        <nav className="flex-1 p-2 space-y-0.5 overflow-y-auto">
          {!sidebarOpen && (
            <button
              type="button"
              onClick={() => setSidebarOpen(true)}
              className="w-full h-9 flex items-center justify-center rounded-lg text-ink-muted hover:text-ink hover:bg-elevated mb-1"
              title="Expand sidebar"
              aria-label="Expand sidebar"
            >
              <PanelLeftOpen className="w-4 h-4" />
            </button>
          )}
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setActiveTab(item.id)}
                title={`${item.label} (${item.shortcut})`}
                className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-sm font-medium transition-colors ${
                  active
                    ? 'bg-accent-soft text-accent'
                    : 'text-ink-secondary hover:text-ink hover:bg-elevated'
                }`}
              >
                <Icon className="w-4 h-4 shrink-0" />
                {sidebarOpen && (
                  <>
                    <span className="flex-1 text-left truncate">{item.label}</span>
                    <span className="text-[11px] font-mono text-ink-muted">{item.shortcut}</span>
                  </>
                )}
              </button>
            );
          })}
        </nav>

        <div className="p-2 border-t border-line space-y-1 shrink-0">
          <button
            type="button"
            onClick={() => setActiveTab('settings')}
            title="Models & Providers"
            className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-sm font-medium transition-colors ${
              activeTab === 'settings'
                ? 'bg-accent-soft text-accent'
                : 'text-ink-secondary hover:text-ink hover:bg-elevated'
            }`}
          >
            <SlidersHorizontal className="w-4 h-4 shrink-0" />
            {sidebarOpen && <span className="truncate">Models</span>}
          </button>
        </div>
      </aside>

      {/* Right Column: Top Bar + Active Workspace */}
      <div className="flex-1 flex flex-col min-w-0 min-h-0">
        <header className="h-14 px-4 bg-surface border-b border-line flex items-center gap-3 shrink-0">
          <h1 className="font-serif font-bold text-lg text-ink shrink-0 hidden sm:block">
            {activeNav?.label || 'Overview'}
          </h1>

          {/* Quick Ask Command Bar */}
          <form onSubmit={submitQuickAsk} className="flex-1 max-w-md ml-auto md:ml-4">
            <div className="relative flex items-center">
              <Search className="w-4 h-4 text-ink-muted absolute left-3 pointer-events-none" />
              <input
                ref={quickInputRef}
                type="text"
                value={quickQuery}
                onChange={(e) => setQuickQuery(e.target.value)}
                placeholder="Ask the archive… (⌘K)"
                className="w-full h-9 pl-9 pr-3 rounded-lg bg-elevated border border-transparent focus:border-accent focus:bg-surface text-sm text-ink placeholder:text-ink-muted outline-none transition-colors"
              />
            </div>
          </form>

          <button
            type="button"
            onClick={() => setActiveTab('settings')}
            className="hidden sm:flex items-center gap-2 h-9 px-3 rounded-lg border border-line bg-surface hover:bg-elevated text-xs font-medium text-ink-secondary transition-colors shrink-0"
            title="Switch active model"
          >
            <span
              className={`w-2 h-2 rounded-full ${
                isLocal ? 'bg-accent-editorial' : 'bg-accent-teal'
              }`}
            />
            <span className="text-ink">{modeLabel}</span>
            <span className="text-ink-muted max-w-[120px] truncate">{modelShort}</span>
          </button>

          <button
            type="button"
            onClick={toggleTheme}
            className="h-9 w-9 rounded-lg border border-line bg-surface hover:bg-elevated flex items-center justify-center text-ink-secondary hover:text-ink transition-colors shrink-0"
            aria-label="Toggle visual theme"
            title={`Switch to ${theme === 'midnight' ? 'Light' : 'Dark'} mode`}
          >
            {theme === 'midnight' ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
          </button>
        </header>

        {/* Mobile Nav Strip */}
        <nav className="md:hidden flex items-center gap-1 px-2 py-1.5 bg-surface border-b border-line overflow-x-auto no-scrollbar shrink-0">
          {[...NAV_ITEMS, { id: 'settings', label: 'Models', icon: SlidersHorizontal }].map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setActiveTab(item.id)}
                className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium whitespace-nowrap shrink-0 ${
                  active ? 'bg-accent-soft text-accent' : 'text-ink-secondary hover:bg-elevated'
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <main className="flex-1 min-h-0 overflow-hidden relative">
          <Suspense fallback={<WorkspaceFallback />}>
            {activeTab === 'home' && <HomePage />}
            {activeTab === 'reader' && <BroadsheetReader />}
            {activeTab === 'agent' && <AgentAssistant />}
            {activeTab === 'timeline' && <TimelineWorkspace />}
            {activeTab === 'graph' && <EntityGraphWorkspace />}
            {activeTab === 'archive' && <ArchiveExplorer />}
            {activeTab === 'ingest' && <UploadTrigger />}
            {activeTab === 'settings' && <ModelSettingsStudio />}
          </Suspense>
        </main>
      </div>
    </div>
  );
}

class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidCatch(error, errorInfo) {
    console.error('React ErrorBoundary caught error:', error, errorInfo);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-canvas text-ink flex items-center justify-center p-6">
          <div className="panel p-8 max-w-md text-center space-y-4">
            <h2 className="font-serif text-2xl font-bold">Something went wrong</h2>
            <p className="text-sm text-ink-secondary font-mono break-words">
              {this.state.error?.message || 'Unexpected rendering error.'}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium hover:opacity-90"
            >
              Reload app
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function App() {
  return (
    <ErrorBoundary>
      <ModelConfigProvider>
        <ActiveHighlightProvider>
          <MainApp />
        </ActiveHighlightProvider>
      </ModelConfigProvider>
    </ErrorBoundary>
  );
}
