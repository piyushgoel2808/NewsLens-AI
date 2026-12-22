import React, { useState, useEffect } from 'react';
import { Check, RefreshCw, KeyRound, Laptop, AlertTriangle } from 'lucide-react';
import { useModelConfig, PRODUCTION_ARCHITECTURE_PRESETS } from '../context/ModelConfigContext';
import { apiFetch } from '../utils/apiDeduplicator';

const TASK_LABELS = [
  ['query_planner', 'Query planning'],
  ['answerer', 'Answer writing'],
  ['answer_verifier', 'Fact checking'],
  ['metadata_extraction', 'Metadata & entities'],
  ['classification', 'Section classification'],
  ['article_segmentation', 'Story splitting'],
  ['visual_extraction', 'Photo & chart reading'],
  ['document_parser', 'PDF layout parser'],
  ['ocr', 'OCR engine'],
  ['embedding', 'Embeddings (vectors)'],
];

export default function ModelSettingsStudio() {
  const {
    taskBindings,
    configuredProviders,
    providerReachability,
    activePreset,
    applyArchitecturePreset,
    updateTaskBinding,
    refreshModelBindings,
    laptopBridgeStatus,
    refreshLaptopStatus,
  } = useModelConfig();

  const [apiKey, setApiKey] = useState(() => {
    try {
      return localStorage.getItem('newslens_api_key') || '';
    } catch {
      return '';
    }
  });
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    refreshModelBindings();
  }, [refreshModelBindings]);

  const handlePreset = async (id) => {
    setBusy(true);
    setMessage(null);
    try {
      await applyArchitecturePreset(id);
      setMessage({ ok: true, text: `Switched to ${PRODUCTION_ARCHITECTURE_PRESETS[id].name}.` });
    } catch (err) {
      setMessage({ ok: false, text: `Could not apply preset: ${err.message}` });
    } finally {
      setBusy(false);
    }
  };

  const handleBinding = async (task, providerId) => {
    try {
      await updateTaskBinding(task, providerId);
      setMessage({ ok: true, text: `Updated ${task.replaceAll('_', ' ')}.` });
    } catch (err) {
      setMessage({ ok: false, text: `Update failed: ${err.message}` });
    }
  };

  const saveApiKey = () => {
    try {
      if (apiKey.trim()) localStorage.setItem('newslens_api_key', apiKey.trim());
      else localStorage.removeItem('newslens_api_key');
      setMessage({ ok: true, text: 'API key saved for browser requests.' });
      refreshModelBindings();
    } catch {
      setMessage({ ok: false, text: 'Could not save API key.' });
    }
  };

  const checkLaptop = async () => {
    await refreshLaptopStatus();
    try {
      const res = await apiFetch('/api/settings/laptop-node/status');
      if (res.ok) setMessage({ ok: true, text: 'Checked local bridge status.' });
    } catch {
      // ignore
    }
  };

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-4xl mx-auto p-4 sm:p-6 space-y-6">
        {message && (
          <div
            className={`panel p-3 text-sm flex items-center gap-2 ${
              message.ok ? 'border-accent-teal/40 text-accent-teal' : 'border-danger/40 text-danger'
            }`}
          >
            {message.ok ? <Check className="w-4 h-4" /> : <AlertTriangle className="w-4 h-4" />}
            <span>{message.text}</span>
          </div>
        )}

        {/* Presets */}
        <section className="space-y-2.5">
          <h2 className="font-serif text-xl font-bold text-ink">Model presets</h2>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            {Object.values(PRODUCTION_ARCHITECTURE_PRESETS).map((preset) => {
              const selected = activePreset === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  disabled={busy}
                  onClick={() => handlePreset(preset.id)}
                  className={`panel panel-hover p-4 text-left space-y-1.5 ${
                    selected ? 'border-accent bg-accent-soft/60' : ''
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-sm text-ink">{preset.name}</span>
                    <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-elevated text-ink-secondary">
                      {selected ? 'Active' : preset.badge}
                    </span>
                  </div>
                  <p className="text-xs text-ink-secondary leading-relaxed">{preset.description}</p>
                </button>
              );
            })}
          </div>
        </section>

        {/* Task Bindings */}
        <section className="panel overflow-hidden">
          <div className="px-4 py-3 border-b border-line flex items-center justify-between">
            <h3 className="font-serif text-lg font-bold text-ink">Task routing</h3>
            <button
              type="button"
              onClick={refreshModelBindings}
              className="text-xs font-medium text-ink-secondary hover:text-accent flex items-center gap-1"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              Refresh
            </button>
          </div>
          <div className="divide-y divide-line">
            {TASK_LABELS.map(([task, label]) => {
              const current = taskBindings?.[task] || '';
              const options = configuredProviders.length
                ? configuredProviders
                : current
                ? [{ id: current, model: current }]
                : [];
              const reachable = providerReachability?.[current];
              return (
                <div key={task} className="px-4 py-2.5 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2 min-w-0">
                    <span
                      className={`w-2 h-2 rounded-full shrink-0 ${
                        reachable === true
                          ? 'bg-accent-teal'
                          : reachable === false
                          ? 'bg-danger'
                          : 'bg-ink-muted/40'
                      }`}
                      title={reachable === true ? 'Reachable' : reachable === false ? 'Unreachable' : 'Unknown'}
                    />
                    <span className="text-sm text-ink truncate">{label}</span>
                  </div>
                  <select
                    value={current}
                    onChange={(e) => handleBinding(task, e.target.value)}
                    className="h-8 px-2.5 rounded-lg bg-elevated border border-line text-xs text-ink font-mono max-w-[240px] outline-none"
                  >
                    {options.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.id}{p.model ? ` (${p.model})` : ''}
                      </option>
                    ))}
                  </select>
                </div>
              );
            })}
          </div>
        </section>

        {/* API Key */}
        <section className="panel p-4 space-y-2.5">
          <div className="flex items-center gap-2">
            <KeyRound className="w-4 h-4 text-accent" />
            <h3 className="text-sm font-semibold text-ink">API key (optional)</h3>
          </div>
          <p className="text-xs text-ink-secondary">
            Stored only in this browser and sent as <code className="bg-elevated px-1 rounded">X-API-Key</code> when authentication is enabled on the backend.
          </p>
          <div className="flex gap-2">
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="Paste API_AUTH_KEY…"
              className="flex-1 h-9 px-3 rounded-lg bg-elevated border border-line text-sm text-ink outline-none focus:border-accent"
            />
            <button
              type="button"
              onClick={saveApiKey}
              className="h-9 px-4 rounded-lg bg-accent text-white text-sm font-medium hover:opacity-90"
            >
              Save
            </button>
          </div>
        </section>

        {/* Local Laptop Node */}
        <section className="panel p-4 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Laptop className="w-4 h-4 text-ink-secondary" />
            <div>
              <p className="text-sm font-medium text-ink">Local laptop node</p>
              <p className="text-xs text-ink-muted">
                {laptopBridgeStatus?.online ? 'Online and reachable' : laptopBridgeStatus?.enabled ? 'Enabled (offline)' : 'Disabled'}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={checkLaptop}
            className="h-8 px-3 rounded-lg border border-line hover:bg-elevated text-xs font-medium text-ink-secondary"
          >
            Check status
          </button>
        </section>
      </div>
    </div>
  );
}
