import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import IdeasPage from '../app/ideas/page';
import * as api from '../lib/api';

jest.mock('../lib/api');

const mockFetchIdeas = api.fetchIdeas as jest.MockedFunction<typeof api.fetchIdeas>;
const mockCreateIdea = api.createIdea as jest.MockedFunction<typeof api.createIdea>;
const mockUpdateIdea = api.updateIdea as jest.MockedFunction<typeof api.updateIdea>;
const mockArchiveIdea = api.archiveIdea as jest.MockedFunction<typeof api.archiveIdea>;
const mockFetchPlaybook = api.fetchPlaybook as jest.MockedFunction<typeof api.fetchPlaybook>;

const sampleIdeas = [
  {
    id: 'idea-1',
    name: 'SaaS Playbook',
    status: 'active' as const,
    hypothesis: 'Target SaaS founders',
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
    archived_at: null,
  },
  {
    id: 'idea-2',
    name: 'Enterprise Playbook',
    status: 'archived' as const,
    hypothesis: 'Target enterprise CTOs',
    created_at: '2024-01-02T00:00:00Z',
    updated_at: '2024-01-03T00:00:00Z',
    archived_at: '2024-01-03T00:00:00Z',
  },
];

const samplePlaybook = {
  idea_id: 'idea-1',
  version: 1,
  config: {
    problem_hypothesis: 'Founders struggle with outreach',
    target_industries: ['SaaS', 'AI'],
    job_titles: ['Founder', 'CTO'],
    company_size: '10-50',
    geography: 'Global',
    qualification_criteria: ['Has budget', 'Decision maker'],
    discovery_questions: ['What are your pain points?'],
    required_evidence: ['Recent funding'],
    invitation_guidelines: 'Keep it short',
    invitation_note_max_chars: 200,
    language: 'en',
    tone: 'professional',
    disqualification_criteria: ['No budget'],
    success_criteria: ['Meeting booked'],
  },
};

describe('IdeasPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchIdeas.mockResolvedValue({ ideas: sampleIdeas, total: 2 });
    mockFetchPlaybook.mockResolvedValue(samplePlaybook);
  });

  it('renders empty state when no ideas exist', async () => {
    mockFetchIdeas.mockResolvedValue({ ideas: [], total: 0 });

    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText(/no ideas yet/i)).toBeInTheDocument();
    });
  });

  it('displays list of ideas with status', async () => {
    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
      expect(screen.getByText('Enterprise Playbook')).toBeInTheDocument();
    });

    expect(screen.getByText('Active')).toBeInTheDocument();
    expect(screen.getByText('Archived')).toBeInTheDocument();
  });

  it('displays hypothesis for each idea', async () => {
    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('Target SaaS founders')).toBeInTheDocument();
      expect(screen.getByText('Target enterprise CTOs')).toBeInTheDocument();
    });
  });

  it('opens create form when Yeni Fikir button is clicked', async () => {
    const user = userEvent.setup();
    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
    });

    const createButton = screen.getByRole('button', { name: /yeni fikir/i });
    await user.click(createButton);

    await waitFor(() => {
      expect(screen.getByText('Name:')).toBeInTheDocument();
      expect(screen.getByText('Hypothesis:')).toBeInTheDocument();
    });
  });

  it('creates a new idea when form is submitted', async () => {
    const user = userEvent.setup();
    mockCreateIdea.mockResolvedValue({
      id: 'idea-new',
      idea: {
        id: 'idea-new',
        name: 'New Idea',
        status: 'active',
        hypothesis: 'New hypothesis',
        created_at: '2024-01-01T00:00:00Z',
        updated_at: '2024-01-01T00:00:00Z',
        archived_at: null,
      },
    });

    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
    });

    const createButton = screen.getByRole('button', { name: /yeni fikir/i });
    await user.click(createButton);

    const nameInput = screen.getByLabelText('Name:');
    await user.type(nameInput, 'New Idea');

    const hypothesisInput = screen.getByLabelText('Hypothesis:');
    await user.type(hypothesisInput, 'New hypothesis');

    const submitButton = screen.getByRole('button', { name: /create/i });
    await user.click(submitButton);

    await waitFor(() => {
      expect(mockCreateIdea).toHaveBeenCalledWith('New Idea', 'New hypothesis');
    });
  });

  it('shows error message when creation fails', async () => {
    const user = userEvent.setup();
    mockCreateIdea.mockRejectedValue(new Error('Name is required'));

    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
    });

    const createButton = screen.getByRole('button', { name: /yeni fikir/i });
    await user.click(createButton);

    const nameInput = screen.getByLabelText('Name:');
    await user.type(nameInput, 'Something');

    const submitButton = screen.getByRole('button', { name: /create/i });
    await user.click(submitButton);

    await waitFor(() => {
      expect(screen.getByText('Name is required')).toBeInTheDocument();
    });
  });

  it('displays playbook for selected idea', async () => {
    const user = userEvent.setup();
    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
    });

    const ideaCard = screen.getByText('SaaS Playbook').closest('[style]');
    if (ideaCard) {
      await user.click(ideaCard);
    }

    await waitFor(() => {
      expect(screen.getByText(/playbook for saas playbook/i)).toBeInTheDocument();
      expect(screen.getByText('Version:')).toBeInTheDocument();
    });
  });

  it('shows edit button for each idea', async () => {
    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
    });

    const editButtons = screen.getAllByRole('button', { name: /edit/i });
    expect(editButtons.length).toBeGreaterThan(0);
  });

  it('shows archive button only for active ideas', async () => {
    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
    });

    const archiveButtons = screen.getAllByRole('button', { name: /archive/i });
    expect(archiveButtons).toHaveLength(1);
  });

  it('archives an idea when archive button is clicked', async () => {
    const user = userEvent.setup();
    mockArchiveIdea.mockResolvedValue({
      id: 'idea-1',
      idea: {
        ...sampleIdeas[0],
        status: 'archived',
      },
    });

    render(<IdeasPage />);

    await waitFor(() => {
      expect(screen.getByText('SaaS Playbook')).toBeInTheDocument();
    });

    const archiveButton = screen.getAllByRole('button', { name: /archive/i })[0];
    await user.click(archiveButton);

    await waitFor(() => {
      expect(mockArchiveIdea).toHaveBeenCalledWith('idea-1');
    });
  });
});
