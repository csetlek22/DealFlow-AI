import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import DailyRunPage from '../app/daily-run/page';
import * as api from '../lib/api';
import * as extension from '../lib/extension';

jest.mock('../lib/api');
jest.mock('../lib/extension');

const mockFetchDailyRuns = api.fetchDailyRuns as jest.MockedFunction<typeof api.fetchDailyRuns>;
const mockFetchLatestDailyRun = api.fetchLatestDailyRun as jest.MockedFunction<typeof api.fetchLatestDailyRun>;
const mockStartDailyRun = api.startDailyRun as jest.MockedFunction<typeof api.startDailyRun>;
const mockApproveDraft = api.approveDraft as jest.MockedFunction<typeof api.approveDraft>;
const mockRejectDraft = api.rejectDraft as jest.MockedFunction<typeof api.rejectDraft>;

describe('DailyRunPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchDailyRuns.mockResolvedValue({
      runs: [
        {
          id: 'run1',
          started_at: '2024-01-01T00:00:00Z',
          ended_at: '2024-01-01T00:05:00Z',
          status: 'completed',
          phase: 'complete',
          stop_reason: null,
          read_count: 10,
          write_count: 5,
          unmatched_count: 0,
        },
      ],
      total: 1,
    });
    mockFetchLatestDailyRun.mockResolvedValue({
      run: {
        id: 'run1',
        started_at: '2024-01-01T00:00:00Z',
        ended_at: '2024-01-01T00:05:00Z',
        status: 'completed',
        phase: 'complete',
        stop_reason: null,
        read_count: 10,
        write_count: 5,
        unmatched_count: 0,
      },
      drafts: [
        {
          id: 'draft1',
          run_id: 'run1',
          prospect_id: 'p1',
          idea_id: 'i1',
          content: 'Hello, thanks for reaching out!',
          language: 'en',
          draft_version: 1,
          status: 'proposed',
          escalation_reason: null,
          person_name: 'John Doe',
          person_linkedin_url: null,
          conversation_url: 'https://www.linkedin.com/messaging/thread/test',
          idea_name: 'Test Idea',
          prospect_state: 'MESSAGE_READY',
          created_at: '2024-01-01T00:00:00Z',
        },
      ],
    });
    mockStartDailyRun.mockResolvedValue({
      run: {
        id: 'run2',
        started_at: '2024-01-02T00:00:00Z',
        ended_at: '2024-01-02T00:05:00Z',
        status: 'completed',
        phase: 'complete',
        stop_reason: null,
        read_count: 15,
        write_count: 8,
        unmatched_count: 0,
      },
    });
    mockApproveDraft.mockResolvedValue({
      id: 'draft1',
      status: 'approved',
    });
    mockRejectDraft.mockResolvedValue({
      id: 'draft1',
      status: 'rejected',
    });
  });

  it('loads and displays latest run status', async () => {
    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText('Daily Run')).toBeInTheDocument();
    });

    expect(screen.getByText('Status:')).toBeInTheDocument();
    // Check for "completed" status (appears in both current run and history)
    const completedElements = screen.getAllByText(/completed/i);
    expect(completedElements.length).toBeGreaterThan(0);
    expect(screen.getByText(/Phase: complete/i)).toBeInTheDocument();
    // "Read: 10" appears in both status section and history
    const readElements = screen.getAllByText(/Read: 10/);
    expect(readElements.length).toBeGreaterThan(0);
    const writtenElements = screen.getAllByText(/Written: 5/);
    expect(writtenElements.length).toBeGreaterThan(0);
  });

  it('displays pending drafts with person and idea names', async () => {
    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    // "Test Idea" appears inside a span with other text ("Test Idea · MESSAGE_READY")
    expect(screen.getByText(/Test Idea/)).toBeInTheDocument();
    expect(screen.getByText('Hello, thanks for reaching out!')).toBeInTheDocument();
    expect(screen.getByText(/MESSAGE_READY/)).toBeInTheDocument();
  });

  it('starts a new run when Start button is clicked', async () => {
    const user = userEvent.setup();
    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText('Start Daily Run')).toBeInTheDocument();
    });

    const startButton = screen.getByRole('button', { name: /Start Daily Run/i });
    await user.click(startButton);

    expect(mockStartDailyRun).toHaveBeenCalled();
  });

  it('approves a draft when Approve button is clicked', async () => {
    const user = userEvent.setup();
    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    const approveButton = screen.getByRole('button', { name: /Approve/i });
    await user.click(approveButton);

    expect(mockApproveDraft).toHaveBeenCalledWith('run1', 'draft1');
  });

  it('rejects a draft when Reject button is clicked', async () => {
    const user = userEvent.setup();
    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    const rejectButton = screen.getByRole('button', { name: /Reject/i });
    await user.click(rejectButton);

    expect(mockRejectDraft).toHaveBeenCalledWith('run1', 'draft1');
  });

  it('copies draft content when Kopyala ve Ac button is clicked', async () => {
    if (!navigator.clipboard) {
      (navigator as any).clipboard = { writeText: jest.fn().mockResolvedValue(undefined) };
    }
    const writeTextSpy = jest.spyOn(navigator.clipboard, 'writeText');

    const user = userEvent.setup();
    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    const copyButton = screen.getByRole('button', { name: /Kopyala ve Ac/i });
    await user.click(copyButton);

    await waitFor(() => {
      expect(writeTextSpy).toHaveBeenCalledWith('Hello, thanks for reaching out!');
      expect(extension.openConversationUrl).toHaveBeenCalledWith('https://www.linkedin.com/messaging/thread/test');
    });
  });

  it('displays run history', async () => {
    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText('Run History')).toBeInTheDocument();
    });

    // Check that history section exists with completed runs
    const runHistorySection = screen.getByText('Run History').closest('section');
    expect(runHistorySection).toBeInTheDocument();
    expect(runHistorySection?.textContent).toMatch(/completed/i);
    expect(runHistorySection?.textContent).toMatch(/Read: 10/);
  });

  it('shows loading state initially', () => {
    mockFetchLatestDailyRun.mockImplementation(
      () => new Promise(() => {}) // Never resolves
    );

    render(<DailyRunPage />);

    expect(screen.getByText(/Loading daily run/i)).toBeInTheDocument();
  });

  it('shows error when API calls fail', async () => {
    mockFetchLatestDailyRun.mockRejectedValue(new Error('Network error'));

    render(<DailyRunPage />);

    await waitFor(() => {
      expect(screen.getByText(/Network error/i)).toBeInTheDocument();
    });
  });
});
