'use client';

import { useEffect, useState } from 'react';
import { fetchSettings, updateSettings, fetchExtensionConfig, updateExtensionConfig } from '../../lib/api';
import type { ModelProviderSettings, ExtensionConfig } from '../../lib/api';

export default function SettingsPage() {
  const [modelProvider, setModelProvider] = useState<ModelProviderSettings>({
    provider: 'deepseek',
    api_key: '',
    base_url: 'https://api.deepseek.com',
    model: 'deepseek-chat',
  });
  const [extensionConfig, setExtensionConfig] = useState<ExtensionConfig>({
    selectors: {},
    version: 1,
  });
  const [playbookDefaults, setPlaybookDefaults] = useState<Record<string, unknown>>({});
  const [selectorsText, setSelectorsText] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    loadSettings();
  }, []);

  const loadSettings = async () => {
    try {
      setLoading(true);
      const settings = await fetchSettings();
      setModelProvider(settings.model_provider);
      setExtensionConfig(settings.extension_config);
      setPlaybookDefaults(settings.playbook_defaults);
      setSelectorsText(JSON.stringify(settings.extension_config.selectors, null, 2));
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : 'Failed to load settings');
    } finally {
      setLoading(false);
    }
  };

  const handleSaveSettings = async () => {
    try {
      setSaving(true);
      setErrorMessage(null);
      await updateSettings({ model_provider: modelProvider });
      setSuccessMessage('Settings saved successfully');
      setTimeout(() => setSuccessMessage(null), 3000);
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : 'Failed to save settings');
    } finally {
      setSaving(false);
    }
  };

  const handleUpdateSelectors = async () => {
    try {
      setSaving(true);
      setErrorMessage(null);
      const selectors = JSON.parse(selectorsText);
      const updated = await updateExtensionConfig(selectors);
      setExtensionConfig(updated);
      setSelectorsText(JSON.stringify(updated.selectors, null, 2));
      setSuccessMessage('Extension config updated successfully');
      setTimeout(() => setSuccessMessage(null), 3000);
    } catch (err) {
      if (err instanceof SyntaxError) {
        setErrorMessage('Invalid JSON format for selectors');
      } else {
        setErrorMessage(err instanceof Error ? err.message : 'Failed to update extension config');
      }
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <main style={styles.main}>
        <h1>Settings</h1>
        <p>Loading settings...</p>
      </main>
    );
  }

  return (
    <main style={styles.main}>
      <h1>Settings</h1>

      {successMessage && (
        <div style={styles.success}>{successMessage}</div>
      )}
      {errorMessage && (
        <div style={styles.error}>{errorMessage}</div>
      )}

      {/* Model Provider Section */}
      <section style={styles.section}>
        <h2>Model Provider</h2>
        <div style={styles.formGroup}>
          <label htmlFor="provider">Provider</label>
          <input
            id="provider"
            type="text"
            value={modelProvider.provider}
            onChange={(e) => setModelProvider({ ...modelProvider, provider: e.target.value })}
            style={styles.input}
          />
        </div>
        <div style={styles.formGroup}>
          <label htmlFor="api_key">API Key</label>
          <input
            id="api_key"
            type="password"
            value={modelProvider.api_key}
            onChange={(e) => setModelProvider({ ...modelProvider, api_key: e.target.value })}
            style={styles.input}
            placeholder="Enter your API key"
          />
        </div>
        <div style={styles.formGroup}>
          <label htmlFor="base_url">Base URL</label>
          <input
            id="base_url"
            type="text"
            value={modelProvider.base_url}
            onChange={(e) => setModelProvider({ ...modelProvider, base_url: e.target.value })}
            style={styles.input}
          />
        </div>
        <div style={styles.formGroup}>
          <label htmlFor="model">Model</label>
          <input
            id="model"
            type="text"
            value={modelProvider.model}
            onChange={(e) => setModelProvider({ ...modelProvider, model: e.target.value })}
            style={styles.input}
          />
        </div>
        <button onClick={handleSaveSettings} disabled={saving} style={styles.button}>
          {saving ? 'Saving...' : 'Save Settings'}
        </button>
      </section>

      {/* Extension Config Section */}
      <section style={styles.section}>
        <h2>Extension Config</h2>
        <div style={styles.formGroup}>
          <label htmlFor="selectors">DOM Selectors</label>
          <textarea
            id="selectors"
            value={selectorsText}
            onChange={(e) => setSelectorsText(e.target.value)}
            style={styles.textarea}
            rows={10}
            placeholder='{"name": ".selector-class", "message": ".msg-selector"}'
          />
          <small style={styles.helpText}>Version: {extensionConfig.version}</small>
        </div>
        <button onClick={handleUpdateSelectors} disabled={saving} style={styles.button}>
          Selector'leri Guncelle
        </button>
      </section>

      {/* Playbook Defaults Section */}
      <section style={styles.section}>
        <h2>Playbook Defaults</h2>
        <pre style={styles.pre}>{JSON.stringify(playbookDefaults, null, 2)}</pre>
      </section>

      {/* Import/Export Section */}
      <section style={styles.section}>
        <h2>Import / Export</h2>
        <p>Import and export functionality is available on the legacy Streamlit interface.</p>
        <p>Use the following endpoints for data management:</p>
        <ul style={styles.list}>
          <li>POST /api/import - Import data from CSV</li>
          <li>GET /api/export - Export data as JSON</li>
        </ul>
      </section>
    </main>
  );
}

const styles: Record<string, React.CSSProperties> = {
  main: {
    padding: '2rem',
    maxWidth: '1000px',
    margin: '0 auto',
    fontFamily: 'system-ui, sans-serif',
  },
  section: {
    marginBottom: '2rem',
    padding: '1.5rem',
    border: '1px solid #eaeaea',
    borderRadius: '8px',
    backgroundColor: '#fafafa',
  },
  formGroup: {
    marginBottom: '1rem',
  },
  input: {
    width: '100%',
    padding: '0.5rem',
    border: '1px solid #ccc',
    borderRadius: '4px',
    fontSize: '0.9rem',
  },
  textarea: {
    width: '100%',
    padding: '0.5rem',
    border: '1px solid #ccc',
    borderRadius: '4px',
    fontSize: '0.9rem',
    fontFamily: 'monospace',
    resize: 'vertical',
  },
  button: {
    padding: '0.75rem 1.5rem',
    background: '#0070f3',
    color: '#fff',
    border: 'none',
    borderRadius: '4px',
    cursor: 'pointer',
    fontSize: '0.9rem',
    marginTop: '0.5rem',
  },
  success: {
    background: '#d4edda',
    color: '#155724',
    padding: '1rem',
    borderRadius: '4px',
    marginBottom: '1rem',
  },
  error: {
    background: '#f8d7da',
    color: '#721c24',
    padding: '1rem',
    borderRadius: '4px',
    marginBottom: '1rem',
  },
  helpText: {
    display: 'block',
    marginTop: '0.5rem',
    color: '#666',
    fontSize: '0.85rem',
  },
  pre: {
    background: '#f5f5f5',
    padding: '1rem',
    borderRadius: '4px',
    overflow: 'auto',
    fontSize: '0.85rem',
  },
  list: {
    marginLeft: '1.5rem',
    lineHeight: '1.8',
  },
};
