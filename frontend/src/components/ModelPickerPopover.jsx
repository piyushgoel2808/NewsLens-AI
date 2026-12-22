import React, { useState, useRef, useEffect } from 'react';
import { ChevronDown, Check, SlidersHorizontal } from 'lucide-react';
import { useModelConfig } from '../context/ModelConfigContext';
import { useActiveHighlight } from '../context/ActiveHighlightContext';

const LABELS = {
  gemini_flash: 'Gemini 2.5 Flash',
  gemini_pro: 'Gemini 2.5 Pro',
  gemini_flash_lite: 'Gemini 2.5 Flash-Lite',
  ollama_llama3: 'Llama 3.1 8B (Local)',
  ollama_deepseek: 'DeepSeek R1 14B (Local)',
  ollama_gemma4_e4b: 'Gemma 4 E4B (Local)',
  ollama_qwen3vl: 'Qwen3-VL (Local)',
};

export default function ModelPickerPopover({ value, onChange, compact = false }) {
  const { configuredProviders, providerReachability, selectedModel, setSelectedModel } = useModelConfig();
  const { setActiveTab } = useActiveHighlight();
  const [open, setOpen] = useState(false);
  const ref = useRef(null);

  const currentId = value || selectedModel || 'gemini_flash';

  useEffect(() => {
    if (!open) return;
    const onOutside = (e) => {
      if (ref.current && !ref.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener('mousedown', onOutside);
    return () => document.removeEventListener('mousedown', onOutside);
  }, [open]);

  const providers = configuredProviders.length
    ? configuredProviders
    : Object.keys(LABELS).map((id) => ({ id, model: LABELS[id] }));

  const label = LABELS[currentId] || currentId;
  const isLocal = currentId.startsWith('ollama') || currentId.startsWith('local') || currentId.startsWith('laptop:');

  const pick = (id) => {
    if (onChange) onChange(id);
    else setSelectedModel(id);
    setOpen(false);
  };

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className={`flex items-center gap-2 rounded-lg border border-line bg-surface hover:bg-elevated text-xs font-medium text-ink transition-colors ${
          compact ? 'h-8 px-2.5' : 'h-9 px-3'
        }`}
      >
        <span className={`w-2 h-2 rounded-full ${isLocal ? 'bg-accent-editorial' : 'bg-accent-teal'}`} />
        <span className="truncate max-w-[160px]">{label}</span>
        <ChevronDown className="w-3.5 h-3.5 text-ink-muted" />
      </button>

      {open && (
        <div className="absolute left-0 mt-1.5 w-64 panel shadow-lg p-1.5 z-40 space-y-0.5 max-h-72 overflow-y-auto">
          {providers.map((p) => {
            const active = p.id === currentId;
            const reach = providerReachability?.[p.id];
            return (
              <button
                key={p.id}
                type="button"
                onClick={() => pick(p.id)}
                className={`w-full px-2.5 py-2 rounded-lg text-left text-xs flex items-center justify-between gap-2 transition-colors ${
                  active ? 'bg-accent-soft text-accent' : 'text-ink hover:bg-elevated'
                }`}
              >
                <span className="flex items-center gap-2 min-w-0">
                  <span
                    className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                      reach === false ? 'bg-danger' : 'bg-accent-teal'
                    }`}
                  />
                  <span className="truncate">{LABELS[p.id] || p.id}</span>
                </span>
                {active && <Check className="w-3.5 h-3.5 shrink-0" />}
              </button>
            );
          })}
          <button
            type="button"
            onClick={() => {
              setOpen(false);
              setActiveTab('settings');
            }}
            className="w-full px-2.5 py-2 mt-1 border-t border-line text-left text-xs text-ink-secondary hover:text-accent flex items-center gap-1.5"
          >
            <SlidersHorizontal className="w-3.5 h-3.5" />
            Manage all models
          </button>
        </div>
      )}
    </div>
  );
}
