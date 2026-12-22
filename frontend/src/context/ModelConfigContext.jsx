import React, { createContext, useContext, useState, useEffect, useCallback, useMemo } from 'react';
import { apiFetch, deduplicatedFetch } from '../utils/apiDeduplicator';

export const DEFAULT_CLOUD_FULL_BINDINGS = {
  query_planner: 'gemini_flash',
  answerer: 'gemini_flash',
  answer_verifier: 'gemini_flash',
  metadata_extraction: 'gemini_flash',
  classification: 'gemini_flash',
  article_segmentation: 'gemini_flash',
  visual_extraction: 'gemini_flash',
  layout_analysis: 'gemini_flash',
  document_parser: 'docling_cloud_parser',
  ocr: 'docling_cloud_parser',
  embedding: 'gemini_embedding',
};

export const PRODUCTION_ARCHITECTURE_PRESETS = {
  cloud_full: {
    id: 'cloud_full',
    name: 'Cloud (Gemini)',
    badge: 'Fastest',
    description: 'Gemini 2.5 Flash for reasoning and vision, Cloud Docling for layout, Gemini Embedding 768d.',
    bindings: { ...DEFAULT_CLOUD_FULL_BINDINGS },
  },
  cloud_hybrid: {
    id: 'cloud_hybrid',
    name: 'Hybrid',
    badge: 'Balanced',
    description: 'Gemini 2.5 Flash for reasoning with local Docling layout parsing and local embeddings.',
    bindings: {
      ...DEFAULT_CLOUD_FULL_BINDINGS,
      document_parser: 'docling_parser',
      ocr: 'docling_parser',
      layout_analysis: 'docling_parser',
      embedding: 'local_embed_bge',
    },
  },
  local_offline: {
    id: 'local_offline',
    name: 'Local (Ollama)',
    badge: 'Private',
    description: 'Runs entirely on your local Ollama models and local Docling parser with zero cloud calls.',
    bindings: {
      query_planner: 'ollama_llama3',
      answerer: 'ollama_llama3',
      answer_verifier: 'ollama_llama3',
      metadata_extraction: 'ollama_llama3',
      classification: 'ollama_llama3',
      article_segmentation: 'ollama_deepseek',
      visual_extraction: 'ollama_gemma4_e4b',
      layout_analysis: 'docling_parser',
      document_parser: 'docling_parser',
      ocr: 'docling_parser',
      embedding: 'embedding_gemma2',
    },
  },
};

const ModelConfigContext = createContext(null);

export function ModelConfigProvider({ children }) {
  // Default to crisp light ('archival'); still supports 'midnight' dark mode.
  const [theme, setThemeState] = useState(() => {
    try {
      return localStorage.getItem('newslens_theme') || 'archival';
    } catch {
      return 'archival';
    }
  });

  const setTheme = useCallback((newTheme) => {
    const valid = newTheme === 'midnight' ? 'midnight' : 'archival';
    setThemeState(valid);
    try {
      localStorage.setItem('newslens_theme', valid);
    } catch {
      // ignore
    }
    document.documentElement.setAttribute('data-theme', valid);
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme(theme === 'midnight' ? 'archival' : 'midnight');
  }, [theme, setTheme]);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  const [taskBindings, setTaskBindings] = useState(() => {
    try {
      const saved = localStorage.getItem('newslens_task_bindings');
      if (saved) {
        const parsed = JSON.parse(saved);
        if (parsed && typeof parsed === 'object') return { ...DEFAULT_CLOUD_FULL_BINDINGS, ...parsed };
      }
    } catch {
      // ignore
    }
    return { ...DEFAULT_CLOUD_FULL_BINDINGS };
  });

  const [configuredProviders, setConfiguredProviders] = useState([]);
  const [providerReachability, setProviderReachability] = useState({});
  const [laptopBridgeStatus, setLaptopBridgeStatus] = useState({ enabled: false, online: false, models: [] });
  const [laptopStatusLoaded, setLaptopStatusLoaded] = useState(false);

  const [selectedModel, setSelectedModelState] = useState(() => {
    try {
      return localStorage.getItem('newslens_selected_model') || 'gemini_flash';
    } catch {
      return 'gemini_flash';
    }
  });

  const activePreset = useMemo(() => {
    const qp = taskBindings?.query_planner || '';
    const ans = taskBindings?.answerer || '';
    const emb = taskBindings?.embedding || '';
    if (qp === 'gemini_flash' && ans === 'gemini_flash' && emb === 'gemini_embedding') return 'cloud_full';
    if (qp === 'gemini_flash' && (emb === 'local_embed_bge' || taskBindings?.layout_analysis === 'docling_parser')) {
      return 'cloud_hybrid';
    }
    if (qp.startsWith('ollama') || qp.startsWith('laptop')) return 'local_offline';
    return 'custom';
  }, [taskBindings]);

  const refreshModelBindings = useCallback(async () => {
    try {
      const data = await deduplicatedFetch('/api/settings/model-bindings');
      if (data?.task_bindings) {
        setTaskBindings((prev) => {
          const next = { ...prev, ...data.task_bindings };
          try {
            localStorage.setItem('newslens_task_bindings', JSON.stringify(next));
          } catch {
            // ignore
          }
          return next;
        });
      }
      if (Array.isArray(data?.configured_providers)) setConfiguredProviders(data.configured_providers);
      if (data?.provider_reachability) setProviderReachability(data.provider_reachability);
      if (Array.isArray(data?.providers_status)) {
        const reach = {};
        data.providers_status.forEach((p) => {
          if (p.id) reach[p.id] = p.reachable ?? p.available ?? false;
        });
        setProviderReachability((prev) => ({ ...prev, ...reach }));
      }
    } catch (err) {
      console.warn('Could not fetch model bindings:', err);
    }
  }, []);

  const refreshLaptopStatus = useCallback(async () => {
    try {
      const res = await apiFetch('/api/settings/laptop-node/status');
      if (res.ok) {
        const data = await res.json();
        setLaptopBridgeStatus({
          enabled: Boolean(data.enabled),
          online: Boolean(data.online),
          models: Array.isArray(data.available_models) ? data.available_models : [],
          tunnel_url: data.tunnel_url || null,
        });
      }
    } catch {
      // optional feature
    } finally {
      setLaptopStatusLoaded(true);
    }
  }, []);

  useEffect(() => {
    refreshModelBindings();
    refreshLaptopStatus();
  }, [refreshModelBindings, refreshLaptopStatus]);

  const updateTaskBinding = useCallback(async (taskOrMap, providerId) => {
    const patch = typeof taskOrMap === 'string' ? { [taskOrMap]: providerId } : taskOrMap;
    setTaskBindings((prev) => {
      const next = { ...prev, ...patch };
      try {
        localStorage.setItem('newslens_task_bindings', JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
    const res = await apiFetch('/api/settings/model-bindings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task_bindings: patch }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }, []);

  const applyArchitecturePreset = useCallback(
    async (presetId) => {
      const preset = PRODUCTION_ARCHITECTURE_PRESETS[presetId];
      if (!preset) return;
      await updateTaskBinding(preset.bindings);
      const primary = preset.bindings.answerer || preset.bindings.query_planner || 'gemini_flash';
      setSelectedModelState(primary);
      try {
        localStorage.setItem('newslens_selected_model', primary);
      } catch {
        // ignore
      }
    },
    [updateTaskBinding]
  );

  const setSelectedModel = useCallback(
    (model, syncToBackend = true) => {
      if (!model) return;
      setSelectedModelState(model);
      try {
        localStorage.setItem('newslens_selected_model', model);
      } catch {
        // ignore
      }
      if (syncToBackend) {
        updateTaskBinding({ query_planner: model, answerer: model }).catch((err) =>
          console.warn('Model sync failed:', err)
        );
      } else {
        setTaskBindings((prev) => ({ ...prev, query_planner: model, answerer: model }));
      }
    },
    [updateTaskBinding]
  );

  return (
    <ModelConfigContext.Provider
      value={{
        theme,
        setTheme,
        toggleTheme,
        taskBindings,
        setTaskBindings,
        configuredProviders,
        providerReachability,
        laptopBridgeStatus,
        laptopStatusLoaded,
        refreshLaptopStatus,
        activePreset,
        selectedModel,
        setSelectedModel,
        updateTaskBinding,
        applyArchitecturePreset,
        refreshModelBindings,
      }}
    >
      {children}
    </ModelConfigContext.Provider>
  );
}

export function useModelConfig() {
  const ctx = useContext(ModelConfigContext);
  if (!ctx) throw new Error('useModelConfig must be used within ModelConfigProvider');
  return ctx;
}
