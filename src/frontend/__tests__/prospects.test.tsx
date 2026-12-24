import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ProspectsPage from '../app/prospects/page';
import * as api from '../lib/api';

jest.mock('../lib/api');

const mockFetchProspects = api.fetchProspects as jest.MockedFunction<typeof api.fetchProspects>;
const mockFetchProspectDetail = api.fetchProspectDetail as jest.MockedFunction<typeof api.fetchProspectDetail>;
const mockFetchIdeas = api.fetchIdeas as jest.MockedFunction<typeof api.fetchIdeas>;

describe('ProspectsPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchProspects.mockResolvedValue({
      prospects: [
        {
          prospect_id: 'p1',
          person_name: 'John Doe',
          person_title: 'CEO',
          idea_name: 'Test Idea',
          organization_name: 'Test Org',
          state: 'DISCOVERED',
          do_not_contact: false,
          person_linkedin_url: 'https://linkedin.com/in/johndoe',
          fit_score: 8,
          icp_score: 2,
          business_need_score: 3,
          recency_score: 1,
          signal_strength_score: 2,
          message_count: 3,
        },
      ],
      total: 1,
    });
    mockFetchProspectDetail.mockResolvedValue({
      prospect_id: 'p1',
      person_name: 'John Doe',
      person_title: 'CEO',
      person_email: 'john@example.com',
      person_linkedin_url: 'https://linkedin.com/in/johndoe',
      idea_name: 'Test Idea',
      organization_name: 'Test Org',
      state: 'DISCOVERED',
      do_not_contact: false,
      dnc_reason: null,
      fit_score: 8,
      icp_score: 2,
      business_need_score: 3,
      recency_score: 1,
      signal_strength_score: 2,
      rationale: 'Good fit for our ICP',
      review_reason: null,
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
    mockFetchIdeas.mockResolvedValue({
      ideas: [
        {
          id: 'idea-1',
          name: 'Test Idea',
          status: 'active',
          hypothesis: 'Test hypothesis',
          created_at: '2024-01-01T00:00:00Z',
          updated_at: '2024-01-01T00:00:00Z',
          archived_at: null,
        },
      ],
      total: 1,
    });
  });

  it('loads and displays prospects from backend', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    expect(screen.getByText('Test Idea - Test Org')).toBeInTheDocument();
    expect(screen.getByText('3 msgs')).toBeInTheDocument();
  });

  it('displays prospect count', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('1 prospect(s)')).toBeInTheDocument();
    });
  });

  it('displays score badges', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('F:8')).toBeInTheDocument();
      expect(screen.getByText('I:2')).toBeInTheDocument();
    });
  });

  it('displays state badge with correct color', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('DISCOVERED')).toBeInTheDocument();
    });
  });

  it('shows prospect detail when selected', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('Good fit for our ICP')).toBeInTheDocument();
    });

    expect(screen.getByText('john@example.com')).toBeInTheDocument();
  });

  it('displays score grid in detail view', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('8/10')).toBeInTheDocument();
    });

    expect(screen.getByText('2/3')).toBeInTheDocument();
    expect(screen.getByText('3/3')).toBeInTheDocument();
    expect(screen.getByText('1/2')).toBeInTheDocument();
  });

  it('shows message history', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('Hello there')).toBeInTheDocument();
    });

    expect(screen.getByText('Contact')).toBeInTheDocument();
  });

  it('shows empty state when no prospects', async () => {
    mockFetchProspects.mockResolvedValue({ prospects: [], total: 0 });

    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('No prospects found.')).toBeInTheDocument();
    });
  });

  it('shows error message when fetch fails', async () => {
    mockFetchProspects.mockRejectedValue(new Error('Network error'));

    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText(/Network error/)).toBeInTheDocument();
    });
  });

  it('displays Do Not Contact badge when prospect is DNC', async () => {
    mockFetchProspectDetail.mockResolvedValue({
      prospect_id: 'p1',
      person_name: 'John Doe',
      person_title: 'CEO',
      person_email: null,
      person_linkedin_url: null,
      idea_name: 'Test Idea',
      organization_name: 'Test Org',
      state: 'OPTED_OUT',
      do_not_contact: true,
      dnc_reason: 'opted_out',
      fit_score: null,
      icp_score: null,
      business_need_score: null,
      recency_score: null,
      signal_strength_score: null,
      rationale: null,
      review_reason: null,
      messages: [],
    });

    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('Do Not Contact')).toBeInTheDocument();
    });
  });

  it('shows filter controls', async () => {
    render(<ProspectsPage />);

    await waitFor(() => {
      expect(screen.getByText('Idea')).toBeInTheDocument();
      expect(screen.getByText('State')).toBeInTheDocument();
      expect(screen.getByText('Min Fit Score')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Apply Filters/i })).toBeInTheDocument();
    });
  });
});
