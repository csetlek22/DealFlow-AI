import { render, screen, waitFor, within } from '@testing-library/react';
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
      scoped_imports: true,
      last_synced_at: '2024-01-01T00:00:00Z',
      conversation_count: 1,
    });
    mockFetchFailedSyncs.mockResolvedValue({
      failed_syncs: [],
      total: 0,
    });
    mockRetryFailedSync.mockResolvedValue({
      conversation_url: 'https://www.linkedin.com/messaging/thread/test',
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

  it('changes the daily import setting without reading messages immediately', async () => {
    const user = userEvent.setup();
    mockTriggerSync.mockImplementation(async (type, limits) => ({
      synced: 0, failed: 0, limits, dailyEnabled: type === 'ENABLE_AUTOMATION',
    }));
    render(<ConversationsPage />);
    const checkbox = await screen.findByRole('checkbox', {name:/Her gün/});
    await user.click(checkbox);
    await waitFor(() => expect(checkbox).toBeChecked());
    await user.click(checkbox);
    await waitFor(() => expect(checkbox).not.toBeChecked());
    expect(mockTriggerSync).toHaveBeenCalledWith('DISABLE_AUTOMATION');
    expect(mockTriggerSync).not.toHaveBeenCalledWith('SYNC_ALL');
  });

  it('loads and displays conversations from backend', async () => {
    render(<ConversationsPage />);
    await userEvent.click(await screen.findByText('Geçmişi göster'));

    await waitFor(() => {
      expect(within(screen.getByRole('complementary')).getByText('John Doe')).toBeInTheDocument();
    });

    expect(screen.getByText('Test Idea - Test Org')).toBeInTheDocument();
    expect(within(screen.getByRole('complementary')).getByText('Hello there')).toBeInTheDocument();
    expect(screen.getByText('2 msgs')).toBeInTheDocument();
  });

  it('starts with new messages, switches to archive and saves both caps', async () => {
    const user = userEvent.setup();
    mockTriggerSync.mockImplementation(async (_type, limits) => ({synced:0, failed:0, limits}));
    render(<ConversationsPage />);
    const count = await screen.findByRole('spinbutton', {name:'Son görüşme sayısı'});
    expect(count).toHaveValue(10);
    expect(mockFetchConversations).not.toHaveBeenCalled();
    expect(mockFetchConversationDetail).not.toHaveBeenCalled();
    expect(mockTriggerSync).not.toHaveBeenCalledWith('SYNC_ALL');
    expect(screen.queryByText('John Doe')).not.toBeInTheDocument();
    await user.clear(count);
    await user.type(count, '4');
    await user.click(screen.getByText('Sınırları kaydet'));
    expect(mockTriggerSync).toHaveBeenCalledWith('SET_LIMITS', {threads:4, messages:10});
    await user.click(screen.getByText('Geçmişi göster'));
    expect(mockFetchConversations).toHaveBeenCalledWith(undefined);
  });

  it('opens the local archive link without requesting a LinkedIn scan', async () => {
    window.history.replaceState(null, '', '/conversations#gecmis');
    render(<ConversationsPage />);
    await screen.findByText('Kayıtlı geçmiş');
    expect(mockFetchConversations).toHaveBeenCalledWith(undefined);
    expect(mockTriggerSync).not.toHaveBeenCalledWith('SYNC_ALL');
    expect(window.location.hash).toBe('');
  });

  it('opens the last saved batch on demand after a restart', async () => {
    mockFetchSyncStatus.mockResolvedValue({last_synced_at:null, conversation_count:10,
      last_scan:{import_id:'persisted', saved:2}});
    render(<ConversationsPage />);
    await userEvent.click(await screen.findByText('Son aktarımı aç'));
    expect(mockFetchConversations).toHaveBeenCalledWith('persisted');
    expect(mockTriggerSync).not.toHaveBeenCalledWith('SYNC_ALL');
  });

  it('displays sync status', async () => {
    render(<ConversationsPage />);

    await waitFor(() => {
      expect(screen.getByText(/Last sync:/)).toBeInTheDocument();
    });
  });

  it('loads only the scan that was just requested and forgets it on reopen', async () => {
    const user = userEvent.setup();
    mockTriggerSync.mockImplementation(async (type, limits) => ({
      synced:0, failed:0, limits, running:type === 'SYNC_ALL', importId:'current'
    }));
    const page = render(<ConversationsPage />);
    await user.click(await screen.findByRole('button', {name:/Senkronize Et/i}));
    expect(mockTriggerSync).toHaveBeenCalledWith('SYNC_ALL');
    await within(screen.getByRole('complementary')).findByText('John Doe');
    expect(mockFetchConversations).toHaveBeenCalledWith('current');
    expect(mockFetchConversationDetail).toHaveBeenCalledWith('p1', 'current');
    page.unmount();
    mockFetchConversations.mockClear();
    render(<ConversationsPage />);
    await screen.findByText('Aktarım bekleniyor');
    expect(mockFetchConversations).not.toHaveBeenCalled();
    expect(screen.queryByText('John Doe')).not.toBeInTheDocument();
  });

  it('never says nothing was saved when the worker reports 23 and the scan is missing', async () => {
    mockFetchConversations.mockResolvedValue({conversations:[],total:0});
    mockTriggerSync.mockImplementation(async (type, limits) => ({
      synced:0, failed:0, limits, running:type==='SYNC_ALL', importId:'scan', saved:23, processed:10, total:10
    }));
    render(<ConversationsPage />);
    await userEvent.click(await screen.findByRole('button', {name:/senkronize et/i}));
    expect(await screen.findByText(/23 mesaj kaydedildi/)).toBeInTheDocument();
    expect(screen.queryByText(/yeni mesaj kaydedilmedi/i)).not.toBeInTheDocument();
    expect(mockFetchConversations).not.toHaveBeenCalledWith(undefined);
    await userEvent.click(screen.getByText('Geçmişi göster'));
    expect(mockFetchConversations).toHaveBeenCalledWith(undefined);
  });

  it('adopts a completed scan even if it finishes before the first poll', async () => {
    mockTriggerSync.mockResolvedValueOnce({synced:0, failed:0, running:true})
      .mockResolvedValue({synced:0, failed:0, running:false, importId:'completed', saved:2, processed:1, total:1});
    render(<ConversationsPage />);
    await waitFor(() => expect(mockFetchConversations).toHaveBeenCalledWith('completed'));
    expect(await within(screen.getByRole('complementary')).findByText('John Doe')).toBeInTheDocument();
  });

  it('stops before opening LinkedIn if port 8000 serves an older API', async () => {
    mockFetchSyncStatus.mockResolvedValue({last_synced_at:null, conversation_count:0});
    render(<ConversationsPage />);
    await userEvent.click(await screen.findByRole('button', {name:/senkronize et/i}));
    expect(await screen.findByText(/Eski DealFlow sunucusu/)).toBeInTheDocument();
    expect(mockTriggerSync).not.toHaveBeenCalledWith('SYNC_ALL');
  });

  it('blocks unbounded sync with an outdated extension', async () => {
    const user = userEvent.setup();
    render(<ConversationsPage />);
    await user.click(await screen.findByRole('button', {name:/senkronize et/i}));
    expect(await screen.findByText(/eklentisini yenileyin/i)).toBeInTheDocument();
    expect(mockTriggerSync).not.toHaveBeenCalledWith('SYNC_ALL');
  });

  it('copies draft text and opens URL when "Kopyala ve Ac" button is clicked', async () => {
    // Ensure clipboard mock is available
    if (!navigator.clipboard) {
      (navigator as any).clipboard = { writeText: jest.fn().mockResolvedValue(undefined) };
    }
    const writeTextSpy = jest.spyOn(navigator.clipboard, 'writeText');

    const user = userEvent.setup();
    render(<ConversationsPage />);
    await userEvent.click(await screen.findByText('Geçmişi göster'));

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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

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
      scoped_imports: true,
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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

    await waitFor(() => {
      expect(within(screen.getByRole('complementary')).getByText('John Doe')).toBeInTheDocument();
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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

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
      scoped_imports: true,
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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

    await waitFor(() => {
      expect(within(screen.getByRole('complementary')).getByText('John Doe')).toBeInTheDocument();
    });

    const select = await screen.findByRole('combobox') as HTMLSelectElement;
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
    await userEvent.click(await screen.findByText('Geçmişi göster'));

    await waitFor(() => {
      expect(within(screen.getByRole('complementary')).getByText('John Doe')).toBeInTheDocument();
    });

    const select = await screen.findByRole('combobox') as HTMLSelectElement;
    await user.selectOptions(select, 'idea2');

    expect(mockReclassifyConversation).toHaveBeenCalledWith('p1', 'idea2');
  });
});
