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
