import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SettingsPage from '../app/settings/page';
import * as api from '../lib/api';

jest.mock('../lib/api');

const mockFetchSettings = api.fetchSettings as jest.MockedFunction<typeof api.fetchSettings>;
const mockUpdateSettings = api.updateSettings as jest.MockedFunction<typeof api.updateSettings>;
const mockFetchExtensionConfig = api.fetchExtensionConfig as jest.MockedFunction<typeof api.fetchExtensionConfig>;
const mockUpdateExtensionConfig = api.updateExtensionConfig as jest.MockedFunction<typeof api.updateExtensionConfig>;

describe('SettingsPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchSettings.mockResolvedValue({
      model_provider: {
        provider: 'deepseek',
        api_key: '',
        base_url: 'https://api.deepseek.com',
        model: 'deepseek-chat',
      },
      extension_config: {
        selectors: {},
        version: 1,
      },
      playbook_defaults: {},
    });
    mockFetchExtensionConfig.mockResolvedValue({
      selectors: {},
      version: 1,
    });
    mockUpdateSettings.mockResolvedValue({ success: true });
    mockUpdateExtensionConfig.mockResolvedValue({
      selectors: {},
      version: 2,
    });
  });

  it('renders model provider section', async () => {
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('Model Provider')).toBeInTheDocument();
    });

    expect(screen.getByText('API Key')).toBeInTheDocument();
    expect(screen.getByText('Base URL')).toBeInTheDocument();
    expect(screen.getByText('Model')).toBeInTheDocument();
  });

  it('renders extension config section', async () => {
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('Extension Config')).toBeInTheDocument();
    });

    expect(screen.getByText('DOM Selectors')).toBeInTheDocument();
  });

  it('renders playbook defaults section', async () => {
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('Playbook Defaults')).toBeInTheDocument();
    });
  });

  it('renders import/export section', async () => {
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('Import / Export')).toBeInTheDocument();
    });
  });

  it('renders "Selector\'leri Guncelle" button', async () => {
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Selector'leri Guncelle/i })).toBeInTheDocument();
    });
  });

  it('submits model provider settings when form is changed', async () => {
    const user = userEvent.setup();
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('Model Provider')).toBeInTheDocument();
    });

    // Find the API key input and change it
    const apiKeyInput = screen.getByLabelText('API Key');
    await user.type(apiKeyInput, 'test-api-key');

    // Submit the form
    const saveButton = screen.getByRole('button', { name: /Save Settings/i });
    await user.click(saveButton);

    await waitFor(() => {
      expect(mockUpdateSettings).toHaveBeenCalled();
    });
  });

  it('submits extension config when "Selector\'leri Guncelle" is clicked', async () => {
    const user = userEvent.setup();
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('DOM Selectors')).toBeInTheDocument();
    });

    // Find the selectors textarea and type new selectors
    const selectorsInput = screen.getByLabelText('DOM Selectors');
    fireEvent.change(selectorsInput, { target: { value: '{"name": ".new-selector"}' } });

    // Click update button
    const updateButton = screen.getByRole('button', { name: /Selector'leri Guncelle/i });
    await user.click(updateButton);

    await waitFor(() => {
      expect(mockUpdateExtensionConfig).toHaveBeenCalled();
    });
  });

  it('displays success message after settings are saved', async () => {
    const user = userEvent.setup();
    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('Model Provider')).toBeInTheDocument();
    });

    const saveButton = screen.getByRole('button', { name: /Save Settings/i });
    await user.click(saveButton);

    await waitFor(() => {
      expect(screen.getByText(/Settings saved successfully/i)).toBeInTheDocument();
    });
  });

  it('displays error message when save fails', async () => {
    const user = userEvent.setup();
    mockUpdateSettings.mockRejectedValueOnce(new Error('Failed to save settings'));

    render(<SettingsPage />);

    await waitFor(() => {
      expect(screen.getByText('Model Provider')).toBeInTheDocument();
    });

    const saveButton = screen.getByRole('button', { name: /Save Settings/i });
    await user.click(saveButton);

    await waitFor(() => {
      expect(screen.getByText(/Failed to save settings/i)).toBeInTheDocument();
    });
  });
});
