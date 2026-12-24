import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ConversationsPage from '../app/conversations/page';
import * as api from '../lib/api';
import * as extension from '../lib/extension';

jest.mock('../lib/api');
jest.mock('../lib/extension');

const mockFetchConversations = api.fetchConversations as jest.MockedFunction<typeof api.fetchConversations>;
const mockFetchConversationDetail = api.fetchConversationDetail as jest.MockedFunction<typeof api.fetchConversationDetail>;
const mockFetchDraft = api.fetchDraft as jest.MockedFunction<typeof api.fetchDraft>;
const mockFetchSyncStatus = api.fetchSyncStatus as jest.MockedFunction<typeof api.fetchSyncStatus>;
const mockFetchFailedSyncs = api.fetchFailedSyncs as jest.MockedFunction<typeof api.fetchFailedSyncs>;
const mockRetryFailedSync = api.retryFailedSync as jest.MockedFunction<typeof api.retryFailedSync>;
const mockFetchIdeas = api.fetchIdeas as jest.MockedFunction<typeof api.fetchIdeas>;
const mockReclassifyConversation = api.reclassifyConversation as jest.MockedFunction<typeof api.reclassifyConversation>;
const mockTriggerSync = extension.triggerSync as jest.MockedFunction<typeof extension.triggerSync>;
const mockOpenConversationUrl = extension.openConversationUrl as jest.MockedFunction<typeof extension.openConversationUrl>;

const mockWriteText = navigator.clipboard.writeText as jest.Mock;

describe('ConversationsPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchConversations.mockResolvedValue({
      conversations: [
        {
          prospect_id: 'p1',
          person_name: 'John Doe',
          person_title: 'CEO',
          idea_name: 'Test Idea',
          organization_name: 'Test Org',
          state: 'AWAITING_REPLY',
          do_not_contact: false,
          last_message_preview: 'Hello there',
          message_count: 2,
        },
      ],
      total: 1,
    });
    mockFetchConversationDetail.mockResolvedValue({
      prospect_id: 'p1',
      person_name: 'John Doe',
      person_title: 'CEO',
      idea_id: 'idea1',
      idea_name: 'Test Idea',
      organization_name: 'Test Org',
      state: 'AWAITING_REPLY',
      do_not_contact: false,
      person_linkedin_url: 'https://linkedin.com/in/johndoe',
      messages: [
        {
          id: 'm1',
          direction: 'inbound',
          content: 'Hello there',
          authored_by: 'user',
          source: 'manual-entry',
          created_at: '2024-01-01T00:00:00Z',
        },
      ],
    });
    mockFetchDraft.mockResolvedValue({
      prospect_id: 'p1',
      id: 'd1',
      content: 'Draft message text',
      created_at: '2024-01-01T00:00:00Z',
    });
    mockFetchSyncStatus.mockResolvedValue({
      last_synced_at: '2024-01-01T00:00:00Z',
      conversation_count: 1,
    });
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [],
      total: 0,
    });
    mockRetryFailedSync.mockResolvedValue({
      id: 'fs1',
      status: 'pending_retry',
      retry_count: 0,
      error_reason: 'Selector not found',
    });
    mockFetchIdeas.mockResolvedValue({
      ideas: [
        { id: 'idea1', name: 'Test Idea', status: 'active', hypothesis: '', created_at: '', updated_at: '', archived_at: null },
        { id: 'idea2', name: 'Other Idea', status: 'active', hypothesis: '', created_at: '', updated_at: '', archived_at: null },
      ],
      total: 2,
    });
    mockReclassifyConversation.mockResolvedValue({
      prospect_id: 'p1',
      old_idea_id: 'idea1',
      new_idea_id: 'idea2',
    });
    mockTriggerSync.mockResolvedValue({ synced: 0, failed: 0 });
    mockOpenConversationUrl.mockImplementation(() => {});
  });

  it('loads and displays conversations from backend', async () => {
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    expect(screen.getByText('Test Idea - Test Org')).toBeInTheDocument();
    expect(screen.getByText('Hello there')).toBeInTheDocument();
    expect(screen.getByText('2 msgs')).toBeInTheDocument();
  });

  it('displays sync status', async () => {
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText(/Last sync:/)).toBeInTheDocument();
    });
  });

  it('triggers sync when "Senkronize Et" button is clicked', async () => {
    const user = userEvent.setup();
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    const syncButton = screen.getByRole('button', { name: /Senkronize Et/i });
    await user.click(syncButton);

    expect(mockTriggerSync).toHaveBeenCalled();
  });

  it('copies draft text and opens URL when "Kopyala ve Ac" button is clicked', async () => {
    // Ensure clipboard mock is available
    if (!navigator.clipboard) {
      (navigator as any).clipboard = { writeText: jest.fn().mockResolvedValue(undefined) };
    }
    const writeTextSpy = jest.spyOn(navigator.clipboard, 'writeText');

    const user = userEvent.setup();
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText('Draft message text')).toBeInTheDocument();
    });

    const copyButton = screen.getByRole('button', { name: /Kopyala ve Ac/i });
    await user.click(copyButton);

    await waitFor(() => {
      expect(writeTextSpy).toHaveBeenCalledWith('Draft message text');
    });
    expect(mockOpenConversationUrl).toHaveBeenCalledWith('https://linkedin.com/in/johndoe');
  });

  it('shows message history', async () => {
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText('Contact')).toBeInTheDocument();
    });

    // "Hello there" appears in both the list preview and the message history
    const messageElements = screen.getAllByText('Hello there');
    expect(messageElements.length).toBeGreaterThan(0);
  });
});

describe('ConversationsPage - Failed Syncs', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchConversations.mockResolvedValue({
      conversations: [
        {
          prospect_id: 'p1',
          person_name: 'John Doe',
          person_title: 'CEO',
          idea_name: 'Test Idea',
          organization_name: 'Test Org',
          state: 'AWAITING_REPLY',
          do_not_contact: false,
          last_message_preview: 'Hello there',
          message_count: 2,
        },
      ],
      total: 1,
    });
    mockFetchConversationDetail.mockResolvedValue({
      prospect_id: 'p1',
      person_name: 'John Doe',
      person_title: 'CEO',
      idea_id: 'idea1',
      idea_name: 'Test Idea',
      organization_name: 'Test Org',
      state: 'AWAITING_REPLY',
      do_not_contact: false,
      person_linkedin_url: 'https://linkedin.com/in/johndoe',
      messages: [],
    });
    mockFetchDraft.mockRejectedValue(new Error('No draft'));
    mockFetchSyncStatus.mockResolvedValue({
      last_synced_at: '2024-01-01T00:00:00Z',
      conversation_count: 1,
    });
    mockFetchIdeas.mockResolvedValue({
      ideas: [
        { id: 'idea1', name: 'Test Idea', status: 'active', hypothesis: '', created_at: '', updated_at: '', archived_at: null },
      ],
      total: 1,
    });
    mockTriggerSync.mockResolvedValue({ synced: 0, failed: 0 });
    mockOpenConversationUrl.mockImplementation(() => {});
  });

  it('shows warning banner when failed syncs exist', async () => {
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [
        {
          id: 'fs1',
          conversation_url: 'https://linkedin.com/msg/123',
          error_reason: 'Selector not found',
          retry_count: 0,
          last_attempted_at: '2024-01-01T00:00:00Z',
          created_at: '2024-01-01T00:00:00Z',
        },
      ],
      total: 1,
    });

    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText(/1 conversation okunamadi/i)).toBeInTheDocument();
    });
  });

  it('does not show warning banner when no failed syncs', async () => {
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [],
      total: 0,
    });

    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    expect(screen.queryByText(/conversation okunamadi/i)).not.toBeInTheDocument();
  });

  it('shows expandable list of failed conversations', async () => {
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [
        {
          id: 'fs1',
          conversation_url: 'https://linkedin.com/msg/123',
          error_reason: 'Selector not found',
          retry_count: 2,
          last_attempted_at: '2024-01-01T00:00:00Z',
          created_at: '2024-01-01T00:00:00Z',
        },
        {
          id: 'fs2',
          conversation_url: 'https://linkedin.com/msg/456',
          error_reason: 'Timeout while loading',
          retry_count: 1,
          last_attempted_at: '2024-01-01T00:00:00Z',
          created_at: '2024-01-01T00:00:00Z',
        },
      ],
      total: 2,
    });

    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText(/2 conversation okunamadi/i)).toBeInTheDocument();
    });

    // Expand the list
    const expandButton = screen.getByRole('button', { name: /2 conversation okunamadi/i });
    await userEvent.click(expandButton);

    // Both failed conversations should be visible
    expect(screen.getByText('https://linkedin.com/msg/123')).toBeInTheDocument();
    expect(screen.getByText('Selector not found')).toBeInTheDocument();
    expect(screen.getByText('https://linkedin.com/msg/456')).toBeInTheDocument();
    expect(screen.getByText('Timeout while loading')).toBeInTheDocument();
  });

  it('shows Tekrar Dene button for each failed conversation', async () => {
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [
        {
          id: 'fs1',
          conversation_url: 'https://linkedin.com/msg/123',
          error_reason: 'Network error',
          retry_count: 0,
          last_attempted_at: '2024-01-01T00:00:00Z',
          created_at: '2024-01-01T00:00:00Z',
        },
      ],
      total: 1,
    });

    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText(/1 conversation okunamadi/i)).toBeInTheDocument();
    });

    // Expand the list
    const expandButton = screen.getByRole('button', { name: /1 conversation okunamadi/i });
    await userEvent.click(expandButton);

    // Retry button should be visible
    const retryButtons = screen.getAllByRole('button', { name: /Tekrar Dene/i });
    expect(retryButtons.length).toBe(1);
  });

  it('calls retry API when Tekrar Dene is clicked', async () => {
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [
        {
          id: 'fs1',
          conversation_url: 'https://linkedin.com/msg/123',
          error_reason: 'Network error',
          retry_count: 0,
          last_attempted_at: '2024-01-01T00:00:00Z',
          created_at: '2024-01-01T00:00:00Z',
        },
      ],
      total: 1,
    });

    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText(/1 conversation okunamadi/i)).toBeInTheDocument();
    });

    // Expand the list
    const expandButton = screen.getByRole('button', { name: /1 conversation okunamadi/i });
    await userEvent.click(expandButton);

    // Click the retry button
    const retryButton = screen.getByRole('button', { name: /Tekrar Dene/i });
    await userEvent.click(retryButton);

    expect(mockRetryFailedSync).toHaveBeenCalledWith('fs1');
  });
});

describe('ConversationsPage - Reclassify', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchConversations.mockResolvedValue({
      conversations: [
        {
          prospect_id: 'p1',
          person_name: 'John Doe',
          person_title: 'CEO',
          idea_name: 'Test Idea',
          organization_name: 'Test Org',
          state: 'AWAITING_REPLY',
          do_not_contact: false,
          last_message_preview: null,
          message_count: 0,
        },
      ],
      total: 1,
    });
    mockFetchConversationDetail.mockResolvedValue({
      prospect_id: 'p1',
      person_name: 'John Doe',
      person_title: 'CEO',
      idea_id: 'idea1',
      idea_name: 'Test Idea',
      organization_name: 'Test Org',
      state: 'AWAITING_REPLY',
      do_not_contact: false,
      person_linkedin_url: 'https://linkedin.com/in/johndoe',
      messages: [],
    });
    mockFetchDraft.mockRejectedValue(new Error('No draft'));
    mockFetchSyncStatus.mockResolvedValue({
      last_synced_at: '2024-01-01T00:00:00Z',
      conversation_count: 1,
    });
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [],
      total: 0,
    });
    mockFetchIdeas.mockResolvedValue({
      ideas: [
        { id: 'idea1', name: 'Test Idea', status: 'active', hypothesis: '', created_at: '', updated_at: '', archived_at: null },
        { id: 'idea2', name: 'Other Idea', status: 'active', hypothesis: '', created_at: '', updated_at: '', archived_at: null },
      ],
      total: 2,
    });
    mockReclassifyConversation.mockResolvedValue({
      prospect_id: 'p1',
      old_idea_id: 'idea1',
      new_idea_id: 'idea2',
    });
    mockTriggerSync.mockResolvedValue({ synced: 0, failed: 0 });
    mockOpenConversationUrl.mockImplementation(() => {});
  });

  it('renders the idea dropdown with active ideas', async () => {
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    const select = screen.getByRole('combobox') as HTMLSelectElement;
    expect(select).toBeInTheDocument();
    expect(select.value).toBe('idea1');

    const options = Array.from(select.querySelectorAll('option'));
    expect(options.length).toBe(2);
    expect(options[0].textContent).toBe('Test Idea');
    expect(options[1].textContent).toBe('Other Idea');
  });

  it('calls reclassifyConversation when idea is changed', async () => {
    const user = userEvent.setup();
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    const select = screen.getByRole('combobox') as HTMLSelectElement;
    await user.selectOptions(select, 'idea2');

    expect(mockReclassifyConversation).toHaveBeenCalledWith('p1', 'idea2');
  });
});
